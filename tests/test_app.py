"""Unit & API integration tests for PowerGrid backend."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

# Ensure project root is importable
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app as pg_app  # noqa: E402
import config  # noqa: E402
from storage import PowerStore  # noqa: E402


@pytest.fixture()
def client(tmp_path: Path, monkeypatch):
    """Provide an isolated Flask test client with a temporary SQLite store."""
    temp_store = PowerStore(db_path=tmp_path / "test.db")
    monkeypatch.setattr(pg_app, "store", temp_store)
    monkeypatch.setattr(config, "API_TOKEN", "")

    with pg_app.state_lock:
        pg_app.state.update(
            {
                "available_power": 1800,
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
                "simulator_enabled": False,
                "simulator_supply": 1800,
                "simulator_auto": False,
                "simulator_algorithm": "greedy",
                "priority_order": list(config.APPLIANCES.keys()),
                "appliances": pg_app._initial_appliances(),
                "events": [],
            }
        )

    with pg_app.sim_lock:
        pg_app.sim_cooldown_until.clear()
        pg_app.sim_requested.update(
            {
                "Emergency Light": True,
                "Computer": True,
                "Fan": True,
                "Water Pump": False,
                "AC": True,
            }
        )
        for k in pg_app.sim_active:
            pg_app.sim_active[k] = False

    pg_app.app.config["TESTING"] = True
    return pg_app.app.test_client()


def test_dashboard_page_renders(client):
    res = client.get("/")
    assert res.status_code == 200
    assert b"PowerGrid" in res.data
    assert b"Load Management" in res.data


def test_initial_state_consistent(client):
    res = client.get("/api/state")
    assert res.status_code == 200
    data = res.get_json()
    assert data["current_load"] == 0
    assert data["headroom"] == 1800
    assert data["data_reliability"] == "NO DATA"
    assert all(not item["on"] for item in data["appliances"].values())


def test_validate_power_rejects_bad_values():
    with pytest.raises(ValueError):
        pg_app.validate_power(True, 100)
    with pytest.raises(ValueError):
        pg_app.validate_power(-1, 100)
    with pytest.raises(ValueError):
        pg_app.validate_power(config.MAX_POWER + 1, 100)
    assert pg_app.validate_power(2000, 500) == (2000, 500)


def test_first_packet_skips_fake_restore_events(client):
    payload = {
        "available_power": 1800,
        "current_load": 400,
        "appliances": {
            "Emergency Light": {"power": 100, "on": True, "requested": True},
            "Computer": {"power": 300, "on": True, "requested": True},
            "Fan": {"power": 200, "on": False, "requested": False},
            "Water Pump": {"power": 500, "on": False, "requested": False},
            "AC": {"power": 800, "on": False, "requested": False},
        },
    }
    res = client.post("/api/telemetry", json=payload)
    assert res.status_code == 200
    events = client.get("/api/events").get_json()["events"]
    assert not any("RESTORED" in e["message"] for e in events)
    assert any("First telemetry packet" in e["message"] for e in events)


def test_load_shed_condition_derived_and_explicit(client):
    # First packet: AC is running
    client.post(
        "/api/telemetry",
        json={
            "available_power": 2000,
            "current_load": 900,
            "appliances": {
                "Emergency Light": {"power": 100, "on": True, "requested": True},
                "AC": {"power": 800, "on": True, "requested": True},
            },
        },
    )
    # Second packet: AC turned off while still requested -> derived as "shed"
    client.post(
        "/api/telemetry",
        json={
            "available_power": 500,
            "current_load": 100,
            "appliances": {
                "Emergency Light": {"power": 100, "on": True, "requested": True},
                "AC": {"power": 800, "on": False, "requested": True},
            },
        },
    )
    state = client.get("/api/state").get_json()
    assert state["appliances"]["AC"]["condition"] == "shed"
    assert state["stats"]["shed_devices"] == 1


def test_mqtt_camelcase_payload_ingestion(client):
    class FakeMsg:
        payload = json.dumps(
            {
                "availablePower": 1500,
                "currentLoad": 600,
                "emergency": True,
                "emergencyRequested": True,
                "computer": True,
                "computerRequested": True,
                "fan": True,
                "fanRequested": True,
                "pump": False,
                "pumpRequested": False,
                "ac": False,
                "acRequested": True,
                "acCondition": "shed",
            }
        ).encode("utf-8")

    pg_app.on_message(None, None, FakeMsg())
    state = client.get("/api/state").get_json()
    assert state["available_power"] == 1500
    assert state["source"] == "mqtt"
    assert state["appliances"]["AC"]["condition"] == "shed"


def test_simulator_priority_shedding_and_controls(client):
    res = client.post("/api/simulator", json={"enabled": True, "supply": 450})
    assert res.status_code == 200

    state = client.get("/api/state").get_json()
    apps = state["appliances"]
    # With 450 W supply, P1 (100W) + P2 (300W) = 400W run; Fan (200W) & AC (800W) cannot run
    assert apps["Emergency Light"]["on"] is True
    assert apps["Computer"]["on"] is True
    assert apps["Fan"]["on"] is False
    assert apps["AC"]["on"] is False
    assert state["current_load"] == 400

    # Turn off Computer via control endpoint -> Fan (200W) should now fit under 450W
    ctrl = client.post("/api/control", json={"appliance": "Computer", "action": "OFF"})
    assert ctrl.status_code == 200
    assert ctrl.get_json()["target"] == "simulator"

    state2 = client.get("/api/state").get_json()
    assert state2["appliances"]["Computer"]["on"] is False
    assert state2["appliances"]["Fan"]["on"] is True


def test_simulator_rejects_bad_supply(client):
    res = client.post("/api/simulator", json={"supply": "not-a-number"})
    assert res.status_code == 400


def test_api_token_protection(client, monkeypatch):
    monkeypatch.setattr(config, "API_TOKEN", "secret-token")
    denied = client.post("/api/control", json={"appliance": "AC", "action": "ON"})
    assert denied.status_code == 401

    bad_tok = client.post(
        "/api/control",
        json={"appliance": "AC", "action": "ON"},
        headers={"X-API-Key": "wrong"},
    )
    assert bad_tok.status_code == 401


def test_history_and_csv_exports(client):
    client.post("/api/simulator", json={"enabled": True, "supply": 1800})
    hist = client.get("/api/history?minutes=15").get_json()
    assert hist["ok"] is True
    assert len(hist["samples"]) >= 1

    csv_tel = client.get("/api/export/telemetry.csv")
    assert csv_tel.status_code == 200
    assert b"available_power_w" in csv_tel.data

    csv_ev = client.get("/api/export/events.csv")
    assert csv_ev.status_code == 200
    assert b"category" in csv_ev.data


def test_simulator_never_marked_stale(client):
    import time as _time

    client.post("/api/simulator", json={"enabled": True, "supply": 1800})
    with pg_app.state_lock:
        pg_app.state["last_message_epoch"] = _time.time() - 120.0

    state = client.get("/api/state").get_json()
    assert state["data_stale"] is False
    assert state["data_reliability"] == "RELIABLE"


def test_auto_drift_bounded_and_manual_override(client):
    res = client.post(
        "/api/simulator",
        json={"auto": True, "min_supply": 600, "max_supply": 1400},
    )
    assert res.status_code == 200
    body = res.get_json()
    assert body["simulator_enabled"] is True
    assert body["simulator_auto"] is True
    assert body["simulator_min"] == 600
    assert body["simulator_max"] == 1400
    assert 600 <= body["simulator_supply"] <= 1400

    # Stepping auto-drift keeps supply strictly within [600, 1400]
    for _ in range(25):
        pg_app._step_auto_supply()
        with pg_app.state_lock:
            assert 600 <= pg_app.state["simulator_supply"] <= 1400

    # Invalid limits rejected
    bad = client.post("/api/simulator", json={"min_supply": 2000, "max_supply": 1000})
    assert bad.status_code == 400

    # Manual slider update pauses auto-drift
    manual = client.post("/api/simulator", json={"supply": 1100})
    assert manual.status_code == 200
    assert manual.get_json()["simulator_auto"] is False
    assert manual.get_json()["simulator_supply"] == 1100


def test_knapsack_algorithm_and_next_to_shed(client):
    # Enable Knapsack with 1000W supply: Emergency(100) + Computer(300) + Fan(200) = 600W
    res = client.post(
        "/api/simulator",
        json={"enabled": True, "supply": 1000, "algorithm": "knapsack"},
    )
    assert res.status_code == 200
    assert res.get_json()["simulator_algorithm"] == "knapsack"

    state = client.get("/api/state").get_json()
    assert state["current_load"] <= 1000
    assert state["next_to_shed"] is not None

    # Direct solver test: with supply=900W and [A(100W, P1), B(800W, P2), C(500W, P3)]
    chosen = pg_app._solve_allocation(
        900, [("A", 100, 1), ("B", 800, 2), ("C", 500, 3)], algorithm="knapsack"
    )
    assert chosen == {"A", "B"}

    # Reject invalid algorithm name
    bad = client.post("/api/simulator", json={"algorithm": "magic"})
    assert bad.status_code == 400


def test_ac_cooldown_after_shed(client):
    # Start with AC running at 2000W
    client.post("/api/simulator", json={"enabled": True, "supply": 2000})
    state1 = client.get("/api/state").get_json()
    assert state1["appliances"]["AC"]["on"] is True

    # Drop supply to 500W -> AC is shed and enters cooldown
    client.post("/api/simulator", json={"supply": 500})
    state2 = client.get("/api/state").get_json()
    assert state2["appliances"]["AC"]["condition"] == "shed"
    assert state2["appliances"]["AC"]["cooldown_remaining"] > 0

    # Even if supply jumps back immediately, AC waits during cooldown
    client.post("/api/simulator", json={"supply": 2500})
    state3 = client.get("/api/state").get_json()
    assert state3["appliances"]["AC"]["on"] is False

    # RESET clears cooldown
    client.post("/api/reset")
    state4 = client.get("/api/state").get_json()
    assert state4["appliances"]["AC"]["on"] is True
    assert state4["appliances"]["AC"]["cooldown_remaining"] == 0


def test_reorder_priorities_endpoint(client):
    new_order = ["Emergency Light", "AC", "Computer", "Fan", "Water Pump"]
    res = client.post("/api/priorities", json={"order": new_order})
    assert res.status_code == 200
    assert res.get_json()["priority_order"] == new_order

    state = client.get("/api/state").get_json()
    assert state["appliances"]["AC"]["priority"] == 2

    # Invalid order rejected
    bad = client.post("/api/priorities", json={"order": ["AC", "Fan"]})
    assert bad.status_code == 400


def test_lttb_downsampling_preserves_endpoints_and_spike():
    from storage import _lttb_downsample

    pts = [{"ts_epoch": float(i), "current_load": 100} for i in range(100)]
    pts[50]["current_load"] = 2500  # prominent spike
    down = _lttb_downsample(pts, 12)
    assert len(down) == 12
    assert down[0]["ts_epoch"] == 0.0
    assert down[-1]["ts_epoch"] == 99.0
    assert max(p["current_load"] for p in down) == 2500


def test_clear_events_endpoint(client):
    client.post("/api/simulator", json={"enabled": True, "supply": 1800})
    res = client.post("/api/events/clear")
    assert res.status_code == 200
    assert res.get_json()["ok"] is True
    events = client.get("/api/events").get_json()["events"]
    assert len(events) == 1
    assert "cleared" in events[0]["message"].lower()
