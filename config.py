"""Central configuration for the PowerGrid Digital Power Management dashboard.

All values can be overridden via environment variables or a local `.env` file.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, Any

BASE_DIR = Path(__file__).resolve().parent


def _load_dotenv(env_path: Path) -> None:
    """Minimal zero-dependency .env loader (does not overwrite existing env vars)."""
    if not env_path.is_file():
        return
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
    except OSError:
        pass


_load_dotenv(BASE_DIR / ".env")


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


# ==========================================
# MQTT & TELEMETRY SETTINGS
# ==========================================

MQTT_BROKER: str = os.environ.get("MQTT_BROKER", "broker.hivemq.com")
MQTT_PORT: int = _env_int("MQTT_PORT", 1883)
MQTT_USE_TLS: bool = _env_bool("MQTT_USE_TLS", False)
MQTT_USERNAME: str = os.environ.get("MQTT_USERNAME", "")
MQTT_PASSWORD: str = os.environ.get("MQTT_PASSWORD", "")

MQTT_TELEMETRY_TOPIC: str = os.environ.get(
    "MQTT_TELEMETRY_TOPIC", "power_management/goutami/telemetry"
)
MQTT_COMMAND_TOPIC: str = os.environ.get(
    "MQTT_COMMAND_TOPIC", "power_management/goutami/command"
)

TELEMETRY_TIMEOUT: int = max(5, _env_int("TELEMETRY_TIMEOUT", 30))
MAX_POWER: int = max(100, _env_int("MAX_POWER", 10000))
NOMINAL_CAPACITY: int = max(100, _env_int("NOMINAL_CAPACITY", 3000))

# ==========================================
# SERVER, SECURITY & STORAGE
# ==========================================

HOST: str = os.environ.get("HOST", "127.0.0.1")
PORT: int = _env_int("PORT", 5000)
FLASK_DEBUG: bool = _env_bool("FLASK_DEBUG", False)
API_TOKEN: str = os.environ.get("API_TOKEN", "").strip()

SIMULATOR_MODE: bool = _env_bool("SIMULATOR_MODE", False)
SIMULATOR_DEFAULT_SUPPLY: int = max(0, min(MAX_POWER, _env_int("SIMULATOR_DEFAULT_SUPPLY", 1800)))
SIMULATOR_INTERVAL: float = max(0.5, float(os.environ.get("SIMULATOR_INTERVAL", "2.0")))

DATABASE_PATH: Path = Path(
    os.environ.get("DATABASE_PATH", str(BASE_DIR / "data" / "powergrid.db"))
)
EVENT_RETENTION: int = max(50, _env_int("EVENT_RETENTION", 500))
HISTORY_RETENTION: int = max(100, _env_int("HISTORY_RETENTION", 2000))

# ==========================================
# APPLIANCE REGISTRY (SINGLE SOURCE OF TRUTH)
# Ordered from highest priority (P1) to lowest (P5)
# ==========================================

APPLIANCES: Dict[str, Dict[str, Any]] = {
    "Emergency Light": {
        "key": "emergency",
        "requested_key": "emergencyRequested",
        "condition_key": "emergencyCondition",
        "command": "EMERGENCY",
        "power": 100,
        "priority": 1,
        "tier": "Critical",
        "color": "#10b981",
        "description": "Essential safety lighting circuit",
    },
    "Computer": {
        "key": "computer",
        "requested_key": "computerRequested",
        "condition_key": "computerCondition",
        "command": "COMPUTER",
        "power": 300,
        "priority": 2,
        "tier": "High",
        "color": "#0070f3",
        "description": "Workstation & monitoring controller",
    },
    "Fan": {
        "key": "fan",
        "requested_key": "fanRequested",
        "condition_key": "fanCondition",
        "command": "FAN",
        "power": 200,
        "priority": 3,
        "tier": "Medium",
        "color": "#8b5cf6",
        "description": "Circulation & cooling fan",
    },
    "Water Pump": {
        "key": "pump",
        "requested_key": "pumpRequested",
        "condition_key": "pumpCondition",
        "command": "PUMP",
        "power": 500,
        "priority": 4,
        "tier": "Low",
        "color": "#f59e0b",
        "description": "Overhead tank transfer pump",
    },
    "AC": {
        "key": "ac",
        "requested_key": "acRequested",
        "condition_key": "acCondition",
        "command": "AC",
        "power": 800,
        "priority": 5,
        "tier": "Sheddable",
        "color": "#ef4444",
        "description": "High-draw HVAC compressor",
    },
}

APPLIANCE_COMMANDS: Dict[str, str] = {
    name: meta["command"] for name, meta in APPLIANCES.items()
}

VALID_CONDITIONS = ("running", "shed", "waiting", "off")
