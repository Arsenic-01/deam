"""PowerGrid — Digital Power Management & Automatic Load Shedding Dashboard.

Flask backend with:
- Resilient HiveMQ / MQTT subscriber & command publisher (optional TLS + auth)
- Thread-safe state management with accurate shed/waiting/running condition tracking
- Server-Sent Events (SSE) live stream at /api/stream
- SQLite persistence for telemetry history, event logs, energy stats & CSV export
- Optional built-in priority load-shedding simulator for demos without Wokwi
"""

from __future__ import annotations

import copy
import json
import logging
import queue
import threading
import time
import uuid
from datetime import datetime
from functools import wraps
from typing import Any, Callable, Dict, List, Optional, Tuple

import paho.mqtt.client as mqtt
from flask import Flask, Response, jsonify, render_template, request, stream_with_context

import config
from storage import PowerStore

# ==========================================
# LOGGING SETUP
# ==========================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("powergrid")

# ==========================================
# FLASK APP & STORE
# ==========================================

app = Flask(__name__)

store = PowerStore(
    db_path=config.DATABASE_PATH,
    event_retention=config.EVENT_RETENTION,
    history_retention=config.HISTORY_RETENTION,
)

# ==========================================
# REAL-TIME SSE BROADCASTER
# ==========================================

class EventBroadcaster:
    """Fan-out queue manager for connected SSE dashboard clients."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: List[queue.Queue] = []

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=32)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def publish(self, event_name: str, payload: Dict[str, Any]) -> None:
        data = (event_name, payload)
        with self._lock:
            dead: List[queue.Queue] = []
            for q in self._subscribers:
                try:
                    q.put_nowait(data)
                except queue.Full:
                    try:
                        q.get_nowait()
                        q.put_nowait(data)
                    except (queue.Empty, queue.Full):
                        dead.append(q)
            for q in dead:
                if q in self._subscribers:
                    self._subscribers.remove(q)


broadcaster = EventBroadcaster()

# ==========================================
# STATE INITIALIZATION
# ==========================================

def _initial_appliances() -> Dict[str, Dict[str, Any]]:
    now_str = datetime.now().strftime("%H:%M:%S")
    return {
        name: {
            "power": meta["power"],
            "priority": meta["priority"],
            "tier": meta["tier"],
            "color": meta["color"],
            "command": meta["command"],
            "description": meta["description"],
            "on": False,
            "requested": False,
            "condition": "off",
            "last_changed": now_str,
        }
        for name, meta in config.APPLIANCES.items()
    }


state_lock = threading.Lock()
mqtt_lock = threading.Lock()
mqtt_client: Optional[mqtt.Client] = None

state: Dict[str, Any] = {
    "available_power": config.SIMULATOR_DEFAULT_SUPPLY,
    "current_load": 0,
    "status": "WAITING FOR ESP32",
    "demo_mode": True,
    "source": "none",

    "mqtt_connected": False,
    "last_message_time": None,
    "last_message_epoch": None,
    "data_age_seconds": None,
    "data_stale": True,
    "data_reliability": "NO DATA",

    "simulator_enabled": config.SIMULATOR_MODE,
    "simulator_supply": config.SIMULATOR_DEFAULT_SUPPLY,
    "simulator_auto": False,
    "simulator_min": 500,
    "simulator_max": 3000,
    "simulator_algorithm": "greedy",
    "priority_order": [
        name
        for name, _ in sorted(config.APPLIANCES.items(), key=lambda kv: kv[1]["priority"])
    ],

    "appliances": _initial_appliances(),
    "events": [],
    "updated_at": datetime.now().strftime("%H:%M:%S"),
}


def _seed_events_from_store() -> None:
    existing = store.get_recent_events(limit=config.EVENT_RETENTION)
    if existing:
        state["events"] = existing
    else:
        ev = store.record_event(
            "Dashboard initialized. Waiting for ESP32 MQTT telemetry...",
            category="system",
            severity="info",
        )
        state["events"] = [ev]


_seed_events_from_store()

# ==========================================
# HELPERS
# ==========================================

def _add_event(message: str, category: str = "system", severity: str = "info") -> Dict[str, Any]:
    """Append event to SQLite + in-memory cache. Must be called under state_lock."""
    ev = store.record_event(message=message, category=category, severity=severity)
    state["events"].insert(0, ev)
    if len(state["events"]) > config.EVENT_RETENTION:
        state["events"] = state["events"][: config.EVENT_RETENTION]
    return ev


def _check_api_token(func: Callable) -> Callable:
    """Optional token guard for mutating endpoints when API_TOKEN is configured."""
    @wraps(func)
    def wrapper(*args, **kwargs):
        if config.API_TOKEN:
            auth_header = request.headers.get("Authorization", "")
            bearer = auth_header[7:].strip() if auth_header.startswith("Bearer ") else ""
            provided = request.headers.get("X-API-Key", "").strip() or bearer
            if provided != config.API_TOKEN:
                return jsonify({"ok": False, "error": "Unauthorized: invalid or missing API token"}), 401
        return func(*args, **kwargs)
    return wrapper


def _build_state_snapshot() -> Dict[str, Any]:
    """Return a JSON-serializable snapshot of state with fresh reliability metrics."""
    now = time.time()
    became_stale = False

    with state_lock:
        if state["simulator_enabled"]:
            # Simulator is actively managed locally — never flag as stale
            state["data_stale"] = False
            state["data_reliability"] = "RELIABLE"
            state["data_age_seconds"] = (
                round(max(0.0, now - state["last_message_epoch"]), 1)
                if state["last_message_epoch"] is not None
                else 0.0
            )
        elif state["last_message_epoch"] is not None:
            age = round(max(0.0, now - state["last_message_epoch"]), 1)
            if age > config.TELEMETRY_TIMEOUT:
                if not state["data_stale"]:
                    state["data_stale"] = True
                    state["data_reliability"] = "IDLE"
                    _add_event(
                        f"Telemetry idle (no update for {age:.0f}s)",
                        category="system",
                        severity="info",
                    )
                    became_stale = True
                else:
                    state["data_reliability"] = "IDLE"
            else:
                state["data_stale"] = False
                state["data_reliability"] = "RELIABLE"
            state["data_age_seconds"] = age
        else:
            state["data_age_seconds"] = None
            state["data_stale"] = True
            state["data_reliability"] = "NO DATA"

        snapshot = {
            "available_power": state["available_power"],
            "current_load": state["current_load"],
            "headroom": state["available_power"] - state["current_load"],
            "status": state["status"],
            "demo_mode": state["demo_mode"],
            "source": state["source"],
            "mqtt_connected": state["mqtt_connected"],
            "last_message_time": state["last_message_time"],
            "last_message_epoch": state["last_message_epoch"],
            "data_age_seconds": state["data_age_seconds"],
            "data_stale": state["data_stale"],
            "data_reliability": state["data_reliability"],
            "simulator_enabled": state["simulator_enabled"],
            "simulator_supply": state["simulator_supply"],
            "simulator_auto": state["simulator_auto"],
            "simulator_min": state["simulator_min"],
            "simulator_max": state["simulator_max"],
            "simulator_algorithm": state["simulator_algorithm"],
            "priority_order": list(state["priority_order"]),
            "updated_at": state["updated_at"],
            "appliances": copy.deepcopy(state["appliances"]),
            "events": copy.deepcopy(state["events"][:50]),
            "config": {
                "max_power": config.MAX_POWER,
                "nominal_capacity": config.NOMINAL_CAPACITY,
                "telemetry_timeout": config.TELEMETRY_TIMEOUT,
                "mqtt_broker": config.MQTT_BROKER,
                "mqtt_port": config.MQTT_PORT,
                "mqtt_use_tls": config.MQTT_USE_TLS,
                "telemetry_topic": config.MQTT_TELEMETRY_TOPIC,
                "command_topic": config.MQTT_COMMAND_TOPIC,
                "auth_required": bool(config.API_TOKEN),
            },
        }

    # Compute live cooldown seconds & which active circuit is "Next to Shed"
    running_by_priority = sorted(
        (
            (item.get("priority", 99), name)
            for name, item in snapshot["appliances"].items()
            if item.get("on")
        ),
        key=lambda pair: pair[0],
        reverse=True,
    )
    snapshot["next_to_shed"] = running_by_priority[0][1] if running_by_priority else None

    with sim_lock:
        for name, item in snapshot["appliances"].items():
            until = sim_cooldown_until.get(name, 0.0)
            item["cooldown_remaining"] = max(0, int(round(until - now)))

    avail = snapshot["available_power"]
    snapshot["stats"] = store.get_stats()
    snapshot["stats"]["utilization_pct"] = (
        round((snapshot["current_load"] / avail) * 100.0, 1) if avail > 0 else 0.0
    )
    snapshot["stats"]["active_devices"] = sum(
        1 for item in snapshot["appliances"].values() if item["on"]
    )
    snapshot["stats"]["shed_devices"] = sum(
        1 for item in snapshot["appliances"].values() if item["condition"] == "shed"
    )
    snapshot["stats"]["waiting_devices"] = sum(
        1 for item in snapshot["appliances"].values() if item["condition"] == "waiting"
    )
    snapshot["stats"]["total_devices"] = len(snapshot["appliances"])

    if became_stale:
        broadcaster.publish("state", snapshot)

    return snapshot


def _broadcast_state() -> Dict[str, Any]:
    snapshot = _build_state_snapshot()
    broadcaster.publish("state", snapshot)
    return snapshot


# ==========================================
# VALIDATION
# ==========================================

def validate_power(available: Any, load: Any) -> Tuple[int, int]:
    if isinstance(available, bool) or isinstance(load, bool):
        raise ValueError("Boolean values are not valid power readings")

    available_int = int(available)
    load_int = int(load)

    if not (0 <= available_int <= config.MAX_POWER):
        raise ValueError(f"Available power must be between 0 and {config.MAX_POWER} W")

    if not (0 <= load_int <= config.MAX_POWER):
        raise ValueError(f"Current load must be between 0 and {config.MAX_POWER} W")

    return available_int, load_int


def _normalize_condition(raw: Any) -> Optional[str]:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("Condition must be a string")
    cond = raw.strip().lower()
    if cond in config.VALID_CONDITIONS:
        return cond
    raise ValueError(f"Invalid appliance condition: {raw}")


def _derive_condition(
    on: bool,
    requested: bool,
    explicit_condition: Optional[str],
    previous: Optional[Dict[str, Any]],
    has_previous: bool,
) -> str:
    if on:
        return "running"
    if explicit_condition in ("shed", "waiting", "off"):
        return explicit_condition
    if not requested:
        return "off"
    if has_previous and previous is not None:
        if previous.get("on") is True or previous.get("condition") == "shed":
            return "shed"
    return "waiting"


def validate_appliances(data: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Validate ESP32 MQTT camelCase appliance fields."""
    appliances: Dict[str, Dict[str, Any]] = {}

    for name, meta in config.APPLIANCES.items():
        key = meta["key"]
        req_key = meta["requested_key"]
        cond_key = meta["condition_key"]

        if key not in data:
            raise KeyError(key)

        actual = data[key]
        requested = data.get(req_key, actual)
        explicit_cond = _normalize_condition(data.get(cond_key))

        if not isinstance(actual, bool):
            raise ValueError(f"Invalid ON/OFF value for {name}")
        if not isinstance(requested, bool):
            raise ValueError(f"Invalid requested state for {name}")

        appliances[name] = {
            "power": meta["power"],
            "priority": meta["priority"],
            "tier": meta["tier"],
            "color": meta["color"],
            "command": meta["command"],
            "description": meta["description"],
            "on": actual,
            "requested": requested,
            "explicit_condition": explicit_cond,
        }

    return appliances


# ==========================================
# UPDATE TELEMETRY (CORE STATE ENGINE)
# ==========================================

def update_telemetry(
    available: int,
    load: int,
    appliances: Dict[str, Dict[str, Any]],
    status: Optional[str] = None,
    source: str = "mqtt",
) -> Tuple[str, Dict[str, Any]]:
    now = time.time()
    time_str = datetime.fromtimestamp(now).strftime("%H:%M:%S")

    with state_lock:
        previous_map = state["appliances"]
        had_previous_data = state["last_message_epoch"] is not None
        was_stale = state["data_stale"]
        old_status = state["status"]

        normalized_appliances: Dict[str, Dict[str, Any]] = {}
        active_count = 0
        shed_count = 0

        for name, item in appliances.items():
            prev = previous_map.get(name)
            meta = config.APPLIANCES.get(name, {})

            actual = bool(item["on"])
            requested = bool(item.get("requested", actual))
            explicit_cond = item.get("explicit_condition") or item.get("condition")
            if explicit_cond not in config.VALID_CONDITIONS:
                explicit_cond = None

            condition = _derive_condition(
                on=actual,
                requested=requested,
                explicit_condition=explicit_cond,
                previous=prev,
                has_previous=had_previous_data,
            )

            last_changed = (
                prev.get("last_changed", time_str)
                if prev and prev.get("on") == actual and prev.get("condition") == condition
                else time_str
            )

            normalized_appliances[name] = {
                "power": int(item.get("power", meta.get("power", 0))),
                "priority": int(item.get("priority", meta.get("priority", 99))),
                "tier": item.get("tier", meta.get("tier", "Standard")),
                "color": item.get("color", meta.get("color", "#0070f3")),
                "command": item.get("command", meta.get("command", "")),
                "description": item.get("description", meta.get("description", "")),
                "on": actual,
                "requested": requested,
                "condition": condition,
                "last_changed": last_changed,
            }

            if actual:
                active_count += 1
            if condition == "shed":
                shed_count += 1

            # Skip transition diffs on the very first packet to avoid fake boot events
            if had_previous_data and prev is not None:
                if prev["on"] != actual:
                    if actual:
                        _add_event(f"{name} RESTORED ({normalized_appliances[name]['power']} W)", "restore", "ok")
                    elif condition == "shed":
                        _add_event(f"{name} LOAD SHED due to insufficient power", "shed", "warn")
                    else:
                        _add_event(f"{name} turned OFF", "system", "info")

                if prev.get("requested", prev["on"]) != requested:
                    req_label = "ON" if requested else "OFF"
                    _add_event(f"{name} {req_label} request received", "request", "info")

                if condition == "waiting" and prev.get("condition") != "waiting":
                    _add_event(f"{name} WAITING: insufficient power headroom", "shed", "warn")

        if had_previous_data and was_stale:
            _add_event("Fresh telemetry restored; reliability recovered", "mqtt", "ok")
        elif not had_previous_data:
            src_label = "Built-in simulator" if source == "simulator" else (
                "MQTT telemetry" if source == "mqtt" else "HTTP telemetry"
            )
            _add_event(f"First telemetry packet received via {src_label}", "system", "ok")

        computed_status = (status or "").strip() or (
            "POWER BALANCED" if load <= available else "POWER SHORTAGE"
        )

        if had_previous_data and computed_status != old_status:
            sev = "warn" if "SHORTAGE" in computed_status.upper() else "ok"
            _add_event(f"System status changed to {computed_status}", "system", sev)

        state["available_power"] = available
        state["current_load"] = load
        state["appliances"] = normalized_appliances
        state["status"] = computed_status
        state["source"] = source
        state["demo_mode"] = source == "simulator"
        state["last_message_time"] = time_str
        state["last_message_epoch"] = now
        state["updated_at"] = time_str
        state["data_age_seconds"] = 0.0
        state["data_stale"] = False
        state["data_reliability"] = "RELIABLE"

        # If real telemetry arrives while simulator is on, automatically yield simulator
        if source in ("mqtt", "http") and state["simulator_enabled"]:
            state["simulator_enabled"] = False
            _add_event("Simulator auto-paused: live telemetry received", "system", "info")

    sample = store.record_telemetry(
        ts_epoch=now,
        available_power=available,
        current_load=load,
        status=computed_status,
        source=source,
        active_count=active_count,
        shed_count=shed_count,
    )

    snapshot = _broadcast_state()
    broadcaster.publish("telemetry", sample)
    return time_str, snapshot


# ==========================================
# BUILT-IN PRIORITY LOAD-SHEDDING SIMULATOR
# ==========================================

sim_lock = threading.Lock()
sim_stop_event = threading.Event()
sim_thread: Optional[threading.Thread] = None

sim_requested: Dict[str, bool] = {
    "Emergency Light": True,
    "Computer": True,
    "Fan": True,
    "Water Pump": False,
    "AC": True,
}
sim_active: Dict[str, bool] = {name: False for name in config.APPLIANCES}
sim_cooldown_until: Dict[str, float] = {}

AC_COOLDOWN_SECONDS = 15
KNAPSACK_STEP_W = 50


def _solve_allocation(
    supply: int,
    candidates: List[Tuple[str, int, int]],
    algorithm: str = "greedy",
) -> set[str]:
    """Select active circuits from (name, power, priority_rank).

    - greedy: walks priority rank 1 -> N and enables each that fits.
    - knapsack: 0/1 Knapsack DP maximizing priority value & minimizing wasted watts.
    """
    if algorithm != "knapsack":
        used = 0
        chosen: set[str] = set()
        for name, power, _ in sorted(candidates, key=lambda c: c[2]):
            if used + power <= supply:
                chosen.add(name)
                used += power
        return chosen

    cap = max(0, supply // KNAPSACK_STEP_W)
    n = len(candidates)
    # Score strongly favors higher priority while breaking ties by fuller watt usage
    values = [max(1, (n - idx)) * 1000 + power for idx, (_, power, _) in enumerate(
        sorted(candidates, key=lambda c: c[2])
    )]
    ordered = sorted(candidates, key=lambda c: c[2])
    weights = [max(0, (power + KNAPSACK_STEP_W - 1) // KNAPSACK_STEP_W) for _, power, _ in ordered]

    dp = [[0] * (cap + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        w, v = weights[i - 1], values[i - 1]
        prev = dp[i - 1]
        curr = dp[i]
        for c in range(cap + 1):
            curr[c] = prev[c]
            if w <= c and prev[c - w] + v > curr[c]:
                curr[c] = prev[c - w] + v

    chosen = set()
    c = cap
    for i in range(n, 0, -1):
        if dp[i][c] != dp[i - 1][c]:
            chosen.add(ordered[i - 1][0])
            c -= weights[i - 1]
    return chosen


def _step_auto_supply() -> None:
    """Smooth bounded random walk simulating real-world grid/solar fluctuations."""
    import random

    with state_lock:
        if not (state["simulator_enabled"] and state["simulator_auto"]):
            return
        cur = state["simulator_supply"]
        lo = state["simulator_min"]
        hi = state["simulator_max"]
        if lo >= hi:
            state["simulator_supply"] = lo
            return

        span = hi - lo
        # Mostly gentle drift; ~22% chance of a sharper dip/surge to trigger shedding
        if random.random() < 0.22:
            target = random.randint(lo, hi)
            step = int((target - cur) * random.uniform(0.45, 0.85))
        else:
            max_step = max(30, int(span * 0.14))
            step = random.randint(-max_step, max_step)

        nxt = max(lo, min(hi, cur + step))
        # Quantize to 10 W steps like the ESP32 potentiometer
        nxt = ((nxt + 5) // 10) * 10
        nxt = max(lo, min(hi, nxt))
        state["simulator_supply"] = nxt


def _compute_and_push_simulator_tick(jitter: bool = False) -> None:
    import random

    with state_lock:
        enabled = state["simulator_enabled"]
        auto_mode = state["simulator_auto"]
        base_supply = state["simulator_supply"]
        algorithm = state["simulator_algorithm"]
        order = list(state["priority_order"])

    if not enabled:
        return

    now = time.time()
    rank_map = {name: idx + 1 for idx, name in enumerate(order)}

    with sim_lock:
        supply = base_supply
        if jitter and not auto_mode:
            supply = max(0, min(config.MAX_POWER, base_supply + random.randint(-60, 60)))

        # Eligible devices: requested ON and not in AC compressor cooldown
        candidates: List[Tuple[str, int, int]] = []
        for name, meta in config.APPLIANCES.items():
            if not sim_requested.get(name, False):
                continue
            in_cooldown = (not sim_active.get(name, False)) and (
                sim_cooldown_until.get(name, 0.0) > now
            )
            if not in_cooldown:
                candidates.append((name, meta["power"], rank_map.get(name, 99)))

        chosen = _solve_allocation(supply, candidates, algorithm=algorithm)

        used = 0
        payload: Dict[str, Dict[str, Any]] = {}

        for name, meta in config.APPLIANCES.items():
            req = sim_requested.get(name, False)
            was_on = sim_active.get(name, False)
            power = meta["power"]
            priority = rank_map.get(name, meta["priority"])

            if name in chosen:
                is_on = True
                used += power
                cond = "running"
            elif req:
                is_on = False
                if was_on:
                    cond = "shed"
                    # Protect AC compressor from rapid short-cycling after shed
                    if name == "AC":
                        sim_cooldown_until[name] = now + AC_COOLDOWN_SECONDS
                else:
                    cond = "waiting"
            else:
                is_on = False
                cond = "off"

            sim_active[name] = is_on
            payload[name] = {
                "power": power,
                "priority": priority,
                "on": is_on,
                "requested": req,
                "condition": cond,
            }

        status = "POWER BALANCED" if used <= supply else "POWER SHORTAGE"

    update_telemetry(
        available=supply,
        load=used,
        appliances=payload,
        status=status,
        source="simulator",
    )


def _apply_simulator_command(command: str) -> None:
    with sim_lock:
        if command == "ALL_OFF":
            for name in sim_requested:
                sim_requested[name] = False
        elif command == "RESET":
            sim_requested.update(
                {
                    "Emergency Light": True,
                    "Computer": True,
                    "Fan": True,
                    "Water Pump": False,
                    "AC": True,
                }
            )
            sim_cooldown_until.clear()
            for name in sim_active:
                sim_active[name] = False
        elif ":" in command:
            cmd_key, action = command.split(":", 1)
            for name, meta in config.APPLIANCES.items():
                if meta["command"] == cmd_key:
                    sim_requested[name] = action == "ON"
                    if action == "OFF":
                        sim_cooldown_until.pop(name, None)
                    break

    with state_lock:
        _add_event(f"Simulator executed command: {command}", "command", "info")
    _compute_and_push_simulator_tick(jitter=False)


def _simulator_loop() -> None:
    logger.info("Simulator thread started (interval=%.1fs)", config.SIMULATOR_INTERVAL)
    while not sim_stop_event.is_set():
        with state_lock:
            enabled = state["simulator_enabled"]
            auto_mode = state["simulator_auto"]
        if enabled:
            try:
                if auto_mode:
                    _step_auto_supply()
                _compute_and_push_simulator_tick(jitter=True)
            except Exception:
                logger.exception("Simulator tick error")
        sim_stop_event.wait(config.SIMULATOR_INTERVAL)


def start_simulator_thread() -> None:
    global sim_thread
    if sim_thread is not None and sim_thread.is_alive():
        return
    sim_stop_event.clear()
    sim_thread = threading.Thread(target=_simulator_loop, daemon=True, name="powergrid-sim")
    sim_thread.start()


# ==========================================
# MQTT CALLBACKS
# ==========================================

def on_connect(client, userdata, flags, reason_code, properties) -> None:
    connected = not reason_code.is_failure if hasattr(reason_code, "is_failure") else reason_code == 0

    with state_lock:
        previous = state["mqtt_connected"]
        state["mqtt_connected"] = connected
        if connected and not previous:
            _add_event(f"MQTT broker connected ({config.MQTT_BROKER}:{config.MQTT_PORT})", "mqtt", "ok")
        elif not connected:
            _add_event(f"MQTT connection failed: {reason_code}", "mqtt", "error")

    if connected:
        logger.info("MQTT connected to %s:%s", config.MQTT_BROKER, config.MQTT_PORT)
        client.subscribe(config.MQTT_TELEMETRY_TOPIC)
        logger.info("Subscribed to telemetry topic: %s", config.MQTT_TELEMETRY_TOPIC)
    else:
        logger.warning("MQTT connection failed: %s", reason_code)

    _broadcast_state()


def on_disconnect(client, userdata, disconnect_flags, reason_code, properties) -> None:
    with state_lock:
        if state["mqtt_connected"]:
            _add_event(f"MQTT connection lost ({reason_code})", "mqtt", "error")
        state["mqtt_connected"] = False

    logger.warning("MQTT disconnected: %s", reason_code)
    _broadcast_state()


def on_message(client, userdata, message) -> None:
    try:
        data = json.loads(message.payload.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Telemetry must be a JSON object")

        available_raw = data.get("availablePower", data.get("available_power"))
        load_raw = data.get("currentLoad", data.get("current_load"))
        if available_raw is None or load_raw is None:
            raise KeyError("availablePower/currentLoad")

        available, load = validate_power(available_raw, load_raw)
        appliances = validate_appliances(data)

        update_telemetry(
            available=available,
            load=load,
            appliances=appliances,
            status=data.get("status"),
            source="mqtt",
        )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError, UnicodeDecodeError) as error:
        with state_lock:
            _add_event(f"Rejected invalid MQTT telemetry: {error}", "error", "error")
        logger.warning("Rejected invalid MQTT telemetry: %s", error)
        _broadcast_state()


def publish_command(command: str) -> Tuple[bool, str]:
    """Send command to simulator (if active) or MQTT broker."""
    with state_lock:
        sim_on = state["simulator_enabled"]

    if sim_on:
        _apply_simulator_command(command)
        return True, "simulator"

    with mqtt_lock:
        client = mqtt_client

    if client is None or not client.is_connected():
        logger.warning("Cannot send command '%s': MQTT disconnected", command)
        return False, "disconnected"

    try:
        result = client.publish(config.MQTT_COMMAND_TOPIC, command, qos=1, retain=False)
        if result.rc == mqtt.MQTT_ERR_SUCCESS:
            logger.info("MQTT command sent: %s", command)
            with state_lock:
                _add_event(f"Command published: {command}", "command", "info")
            _broadcast_state()
            return True, "mqtt"
        logger.error("MQTT command publish failed (rc=%s)", result.rc)
        return False, "publish_failed"
    except Exception as error:
        logger.exception("MQTT publish error: %s", error)
        return False, "error"


def start_mqtt() -> Optional[mqtt.Client]:
    """Start paho-mqtt client with async connect & automatic retries."""
    global mqtt_client

    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"PowerGrid-{uuid.uuid4().hex[:8]}",
        protocol=mqtt.MQTTv311,
    )

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    client.reconnect_delay_set(min_delay=1, max_delay=15)

    if config.MQTT_USERNAME:
        client.username_pw_set(config.MQTT_USERNAME, config.MQTT_PASSWORD or None)

    if config.MQTT_USE_TLS:
        client.tls_set()

    with mqtt_lock:
        mqtt_client = client

    try:
        logger.info("Initiating async MQTT connection to %s:%s", config.MQTT_BROKER, config.MQTT_PORT)
        client.connect_async(config.MQTT_BROKER, config.MQTT_PORT, keepalive=60)
        client.loop_start()
        return client
    except Exception as error:
        logger.error("Could not start MQTT client: %s", error)
        return None


# ==========================================
# PAGE & API ROUTES
# ==========================================

@app.get("/")
def dashboard():
    return render_template("index.html")


@app.get("/api/health")
def health():
    with state_lock:
        return jsonify(
            {
                "ok": True,
                "mqtt_connected": state["mqtt_connected"],
                "simulator_enabled": state["simulator_enabled"],
                "data_reliability": state["data_reliability"],
            }
        )


@app.get("/api/state")
def get_state():
    return jsonify(_build_state_snapshot())


@app.get("/api/stream")
def stream_state():
    """Server-Sent Events endpoint for low-latency live updates."""
    def event_generator():
        q = broadcaster.subscribe()
        try:
            # Send initial state immediately on connect
            initial = _build_state_snapshot()
            yield f"event: state\ndata: {json.dumps(initial)}\n\n"

            while True:
                try:
                    event_name, payload = q.get(timeout=2.0)
                    yield f"event: {event_name}\ndata: {json.dumps(payload)}\n\n"
                except queue.Empty:
                    # Heartbeat keeps connection open and updates telemetry age/stale detection
                    snapshot = _build_state_snapshot()
                    yield f"event: state\ndata: {json.dumps(snapshot)}\n\n"
        except GeneratorExit:
            pass
        finally:
            broadcaster.unsubscribe(q)

    return Response(
        stream_with_context(event_generator()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@app.get("/api/history")
def get_history():
    raw_minutes = request.args.get("minutes", "15").strip().lower()
    minutes: Optional[float]
    if raw_minutes in ("all", "0", ""):
        minutes = None
    else:
        try:
            minutes = max(0.5, min(1440.0, float(raw_minutes)))
        except ValueError:
            return jsonify({"ok": False, "error": "Invalid minutes parameter"}), 400

    try:
        limit = int(request.args.get("limit", "300"))
    except ValueError:
        limit = 300

    samples = store.get_recent_telemetry(minutes=minutes, limit=limit)
    return jsonify({"ok": True, "samples": samples})


@app.get("/api/events")
def get_events():
    category = request.args.get("category", "all")
    search = request.args.get("q", "")
    try:
        limit = int(request.args.get("limit", "200"))
    except ValueError:
        limit = 200
    events = store.get_recent_events(category=category, search=search, limit=limit)
    return jsonify({"ok": True, "events": events})


@app.post("/api/events/clear")
@_check_api_token
def clear_events():
    deleted = store.clear_events()
    with state_lock:
        state["events"] = []
        _add_event(f"Event log cleared ({deleted} entries removed)", "system", "info")
    _broadcast_state()
    return jsonify({"ok": True, "deleted": deleted})


@app.get("/api/export/telemetry.csv")
def export_telemetry():
    csv_data = store.export_telemetry_csv()
    return Response(
        csv_data,
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=powergrid-telemetry.csv"},
    )


@app.get("/api/export/events.csv")
def export_events():
    csv_data = store.export_events_csv()
    return Response(
        csv_data,
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=powergrid-events.csv"},
    )


@app.post("/api/control")
@_check_api_token
def control_appliance():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"ok": False, "error": "Expected a JSON object"}), 400

    appliance = data.get("appliance")
    action = data.get("action")

    if appliance not in config.APPLIANCE_COMMANDS:
        return jsonify({"ok": False, "error": "Unknown appliance"}), 400

    if not isinstance(action, str):
        return jsonify({"ok": False, "error": "Action must be ON or OFF"}), 400

    action = action.strip().upper()
    if action not in ("ON", "OFF"):
        return jsonify({"ok": False, "error": "Action must be ON or OFF"}), 400

    command = f"{config.APPLIANCE_COMMANDS[appliance]}:{action}"
    success, target = publish_command(command)

    if not success:
        return jsonify(
            {
                "ok": False,
                "error": "Could not send command. MQTT is disconnected (enable Simulator in Settings to test offline).",
            }
        ), 503

    return jsonify(
        {
            "ok": True,
            "message": f"{appliance} {action} command sent via {target}",
            "command": command,
            "target": target,
        }
    )


@app.post("/api/all-off")
@_check_api_token
def all_appliances_off():
    success, target = publish_command("ALL_OFF")
    if not success:
        return jsonify(
            {
                "ok": False,
                "error": "Could not send command. MQTT is disconnected.",
            }
        ), 503
    return jsonify({"ok": True, "message": f"ALL_OFF command sent via {target}", "target": target})


@app.post("/api/reset")
@_check_api_token
def reset_system():
    success, target = publish_command("RESET")
    if not success:
        return jsonify(
            {
                "ok": False,
                "error": "Could not send RESET command. MQTT is disconnected.",
            }
        ), 503
    return jsonify({"ok": True, "message": f"RESET command sent via {target}", "target": target})


@app.post("/api/simulator")
@_check_api_token
def configure_simulator():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"ok": False, "error": "Expected a JSON object"}), 400

    enabled_changed = False
    new_enabled: Optional[bool] = None

    with state_lock:
        if "enabled" in data:
            if not isinstance(data["enabled"], bool):
                return jsonify({"ok": False, "error": "'enabled' must be a boolean"}), 400
            if state["simulator_enabled"] != data["enabled"]:
                state["simulator_enabled"] = data["enabled"]
                enabled_changed = True
                new_enabled = data["enabled"]
                msg = "Built-in simulator enabled" if new_enabled else "Built-in simulator paused"
                _add_event(msg, "system", "info")

        if "min_supply" in data or "max_supply" in data:
            new_min = state["simulator_min"]
            new_max = state["simulator_max"]
            if "min_supply" in data:
                if isinstance(data["min_supply"], bool):
                    return jsonify({"ok": False, "error": "Invalid min_supply"}), 400
                try:
                    new_min = int(data["min_supply"])
                except (TypeError, ValueError):
                    return jsonify({"ok": False, "error": "min_supply must be an integer"}), 400
            if "max_supply" in data:
                if isinstance(data["max_supply"], bool):
                    return jsonify({"ok": False, "error": "Invalid max_supply"}), 400
                try:
                    new_max = int(data["max_supply"])
                except (TypeError, ValueError):
                    return jsonify({"ok": False, "error": "max_supply must be an integer"}), 400
            if not (0 <= new_min <= config.MAX_POWER and 0 <= new_max <= config.MAX_POWER):
                return jsonify(
                    {"ok": False, "error": f"Limits must be between 0 and {config.MAX_POWER} W"}
                ), 400
            if new_min >= new_max:
                return jsonify(
                    {"ok": False, "error": "min_supply must be less than max_supply"}
                ), 400
            state["simulator_min"] = new_min
            state["simulator_max"] = new_max
            state["simulator_supply"] = max(new_min, min(new_max, state["simulator_supply"]))

        if "auto" in data:
            if not isinstance(data["auto"], bool):
                return jsonify({"ok": False, "error": "'auto' must be a boolean"}), 400
            if state["simulator_auto"] != data["auto"]:
                state["simulator_auto"] = data["auto"]
                _add_event(
                    (
                        f"Auto-drift enabled ({state['simulator_min']}–{state['simulator_max']} W)"
                        if data["auto"]
                        else "Auto-drift stopped"
                    ),
                    "system",
                    "info",
                )
            # Turning auto-drift on automatically enables simulator if it was off
            if data["auto"] and not state["simulator_enabled"]:
                state["simulator_enabled"] = True
                enabled_changed = True
                _add_event("Built-in simulator enabled for auto-drift", "system", "info")

        if "supply" in data:
            supply_val = data["supply"]
            if isinstance(supply_val, bool):
                return jsonify({"ok": False, "error": "Invalid supply value"}), 400
            try:
                supply_int = int(supply_val)
            except (TypeError, ValueError):
                return jsonify({"ok": False, "error": "Supply must be an integer"}), 400
            if not (0 <= supply_int <= config.MAX_POWER):
                return jsonify(
                    {"ok": False, "error": f"Supply must be 0-{config.MAX_POWER} W"}
                ), 400
            state["simulator_supply"] = supply_int
            # Manual slider override turns off auto-drift unless caller explicitly kept it
            if "auto" not in data and state["simulator_auto"]:
                state["simulator_auto"] = False

        if "algorithm" in data:
            algo = str(data["algorithm"]).strip().lower()
            if algo not in ("greedy", "knapsack"):
                return jsonify({"ok": False, "error": "algorithm must be 'greedy' or 'knapsack'"}), 400
            if state["simulator_algorithm"] != algo:
                state["simulator_algorithm"] = algo
                label = "0/1 Knapsack (Optimal)" if algo == "knapsack" else "Greedy Priority"
                _add_event(f"Allocation solver switched to {label}", "system", "info")

        if not state["simulator_enabled"] and state["simulator_auto"]:
            state["simulator_auto"] = False

        sim_enabled = state["simulator_enabled"]
        sim_supply = state["simulator_supply"]
        sim_auto = state["simulator_auto"]
        sim_min = state["simulator_min"]
        sim_max = state["simulator_max"]
        sim_algo = state["simulator_algorithm"]

    if sim_enabled:
        start_simulator_thread()
        _compute_and_push_simulator_tick(jitter=False)
    elif enabled_changed:
        _broadcast_state()

    return jsonify(
        {
            "ok": True,
            "simulator_enabled": sim_enabled,
            "simulator_supply": sim_supply,
            "simulator_auto": sim_auto,
            "simulator_min": sim_min,
            "simulator_max": sim_max,
            "simulator_algorithm": sim_algo,
        }
    )


@app.post("/api/priorities")
@_check_api_token
def update_priorities():
    """Reorder circuit priority tiers (P1 -> P5)."""
    data = request.get_json(silent=True)
    order = data.get("order") if isinstance(data, dict) else None
    if not isinstance(order, list) or len(order) != len(config.APPLIANCES):
        return jsonify({"ok": False, "error": "Provide full 'order' list of all appliances"}), 400
    if set(order) != set(config.APPLIANCES.keys()):
        return jsonify({"ok": False, "error": "Order list must match known appliances"}), 400

    with state_lock:
        state["priority_order"] = list(order)
        for idx, name in enumerate(order):
            if name in state["appliances"]:
                state["appliances"][name]["priority"] = idx + 1
        _add_event(f"Priority order updated: {' → '.join(order)}", "system", "info")
        sim_enabled = state["simulator_enabled"]

    if sim_enabled:
        _compute_and_push_simulator_tick(jitter=False)
    else:
        _broadcast_state()

    return jsonify({"ok": True, "priority_order": order})


@app.post("/api/telemetry")
@_check_api_token
def telemetry():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"ok": False, "error": "Expected a JSON object"}), 400

    try:
        available_raw = data.get("available_power", data.get("availablePower"))
        load_raw = data.get("current_load", data.get("currentLoad"))
        if available_raw is None or load_raw is None:
            raise KeyError("available_power/current_load")

        available, load = validate_power(available_raw, load_raw)

        # Support both nested `appliances` dict (snake_case HTTP schema)
        # and flat ESP32 camelCase MQTT schema
        if "appliances" in data:
            incoming = data["appliances"]
            if not isinstance(incoming, dict):
                raise ValueError("Appliances must be an object")

            appliances: Dict[str, Dict[str, Any]] = {}
            for name, item in incoming.items():
                if not isinstance(item, dict):
                    raise ValueError(f"Invalid appliance entry for {name}")
                power = item.get("power", config.APPLIANCES.get(name, {}).get("power", 0))
                on = item.get("on")
                requested = item.get("requested", on)
                explicit_cond = _normalize_condition(item.get("condition"))

                if isinstance(power, bool) or not isinstance(on, bool):
                    raise ValueError(f"Invalid power or state for {name}")
                if not isinstance(requested, bool):
                    raise ValueError(f"Invalid requested state for {name}")

                power = int(power)
                if not (0 <= power <= config.MAX_POWER):
                    raise ValueError(f"Invalid power rating for {name}")

                appliances[name] = {
                    "power": power,
                    "on": on,
                    "requested": requested,
                    "explicit_condition": explicit_cond,
                }
        else:
            appliances = validate_appliances(data)

        updated_at, _ = update_telemetry(
            available=available,
            load=load,
            appliances=appliances,
            status=data.get("status"),
            source="http",
        )
        return jsonify({"ok": True, "updated_at": updated_at})

    except (KeyError, TypeError, ValueError) as error:
        return jsonify({"ok": False, "error": str(error)}), 400


# ==========================================
# ENTRYPOINT
# ==========================================

def init_services() -> None:
    start_mqtt()
    start_simulator_thread()
    if config.SIMULATOR_MODE:
        _compute_and_push_simulator_tick(jitter=False)


if __name__ == "__main__":
    init_services()
    app.run(
        host=config.HOST,
        port=config.PORT,
        debug=config.FLASK_DEBUG,
        use_reloader=False,
        threaded=True,
    )
