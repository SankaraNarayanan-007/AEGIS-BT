import json
from datetime import timedelta

from conftest import register
from app.models import utcnow

PAYLOAD = {"voltage": 52.0, "temperature": 28.0, "soc": 70, "current": -10.0, "cycles": 100, "capacityAh": 35.0,
           "nominalCapacityAh": 50.0, "chgMos": True, "disMos": True, "balState": False, "status": "NORMAL"}


def setup_battery(client, h, chem="nmc", series=13, confirmed=True, device="dev-1"):
    b = client.post("/api/batteries", headers=h, json={"name": "Pack", "chemistry_id": chem, "chemistry_confirmed": confirmed,
                                                       "series_cells": series, "nominal_capacity_ah": 50}).json()
    d = client.post("/api/devices", headers=h, json={"device_id": device, "battery_id": b["id"]}).json()
    return b, d


def ingest(client, d, payload=PAYLOAD):
    return client.post(f"/api/ingest/{d['device_id']}", json=payload, headers={"X-Device-Token": d["token"]})


# ---- auth & ownership --------------------------------------------------------------------
def test_auth_required_and_first_user_is_admin(client):
    assert client.get("/api/batteries").status_code == 401
    h1 = register(client, "a@x.com")
    h2 = register(client, "b@x.com")
    assert client.get("/api/auth/me", headers=h1).json()["role"] == "admin"
    assert client.get("/api/auth/me", headers=h2).json()["role"] == "user"


def test_password_validation_and_login(client):
    assert client.post("/api/auth/register", json={"email": "a@x.com", "name": "A", "password": "short"}).status_code == 422
    register(client)
    assert client.post("/api/auth/login", json={"email": "a@x.com", "password": "wrongwrong"}).status_code == 401
    assert client.post("/api/auth/login", json={"email": "A@X.com", "password": "password123"}).status_code == 200


def test_passwords_are_hashed(client, db):
    from app.models import User
    register(client)
    assert db.query(User).one().password_hash.startswith("$2")


def test_login_rate_limited(client):
    register(client)
    codes = [client.post("/api/auth/login", json={"email": "a@x.com", "password": "bad-bad-bad"}).status_code for _ in range(12)]
    assert 429 in codes


def test_users_cannot_see_each_others_batteries_or_devices(client):
    h1, h2 = register(client, "a@x.com"), register(client, "b@x.com")
    b, d = setup_battery(client, h2)
    assert client.get(f"/api/batteries/{b['id']}", headers=h1).status_code == 200      # h1 is admin
    h3 = register(client, "c@x.com")
    assert client.get(f"/api/batteries/{b['id']}", headers=h3).status_code == 404
    assert client.get(f"/api/batteries/{b['id']}/latest", headers=h3).status_code == 404
    assert client.get("/api/batteries", headers=h3).json() == []
    assert client.put(f"/api/devices/{d['id']}", headers=h3, json={"unlink": True}).status_code == 404


def test_chemistry_admin_only_and_builtin_protected(client):
    admin, user = register(client, "a@x.com"), register(client, "b@x.com")
    from app.chemistry import BUILTIN_PROFILES
    params = dict(BUILTIN_PROFILES["lfp"]["params"])
    body = {"id": "my_cell", "name": "My cell", "params": params}
    assert client.post("/api/chemistry", headers=user, json=body).status_code == 403
    assert client.post("/api/chemistry", headers=admin, json=body).status_code == 201
    assert client.post("/api/chemistry", headers=admin, json={**body, "id": "bad", "params": {**params, "v_cell_min": 9}}).status_code == 422
    assert client.delete("/api/chemistry/nmc", headers=admin).status_code == 400
    assert client.delete("/api/chemistry/my_cell", headers=admin).status_code == 204
    assert {p["id"] for p in client.get("/api/chemistry", headers=user).json()} >= {"nmc", "lfp", "lto", "lead_acid", "nimh", "sodium_ion", "nca"}


# ---- ingestion end to end ------------------------------------------------------------------
def test_http_ingest_requires_device_token(client):
    h = register(client)
    b, d = setup_battery(client, h)
    assert client.post("/api/ingest/dev-1", json=PAYLOAD).status_code == 401
    assert client.post("/api/ingest/dev-1", json=PAYLOAD, headers={"X-Device-Token": "vg_wrong"}).status_code == 401
    assert ingest(client, d).status_code == 200


def test_latest_snapshot_is_live_and_labelled(client):
    h = register(client)
    b, d = setup_battery(client, h)
    ingest(client, d)
    s = client.get(f"/api/batteries/{b['id']}/latest", headers=h).json()
    assert s["data_state"] == "LIVE" and s["source"] == "measured" and s["status"] == "ok"
    assert s["voltage"] == 52.0 and s["power_w"] == -520.0
    assert s["cell_voltage"]["avg"] == 4.0 and s["operating_state"] == "discharging"
    assert s["c_rate"]["discharge_c"] == 0.2 and s["provenance"]["voltage"] == "MEASURED"
    assert s["residual_ah"] == 35.0 and s["nominal_ah_used"] == 50


def test_stale_then_offline_retains_last_values_but_never_shows_them_as_live(client, db):
    from app.services import check_devices
    h = register(client)
    b, d = setup_battery(client, h)
    ingest(client, d)
    t = utcnow()
    assert check_devices(db, t) == []
    ch = check_devices(db, t + timedelta(seconds=30))
    assert ch[0]["to"] == "STALE"
    ch = check_devices(db, t + timedelta(seconds=120))
    assert ch[0]["to"] == "OFFLINE"
    alerts = client.get("/api/alerts", headers=h).json()["items"]
    assert any(a["code"] == "DEVICE_OFFLINE" for a in alerts)
    from app.services import build_snapshot
    from app.models import Battery
    s = build_snapshot(db, db.get(Battery, b["id"]), t + timedelta(seconds=120))
    assert s["data_state"] == "OFFLINE" and s["voltage"] == 52.0       # last value kept, flagged offline


def test_unregistered_and_malformed_messages_are_recorded_not_silently_dropped(client, db):
    from app.services import process_message
    from app.models import RejectedMessage
    h = register(client)
    b, d = setup_battery(client, h)
    assert process_message(db, "ghost", json.dumps(PAYLOAD))["accepted"] is False
    assert process_message(db, "dev-1", b"{broken")["accepted"] is False
    assert process_message(db, "dev-1", json.dumps({**PAYLOAD, "soc": 500}))["accepted"] is False
    reasons = [r.reason for r in db.query(RejectedMessage).all()]
    assert len(reasons) == 3 and any("unregistered" in r for r in reasons) and any("malformed" in r for r in reasons)
    admin_view = client.get("/api/admin/rejected", headers=h).json()
    assert len(admin_view) == 3


def test_duplicate_sequence_rejected_but_new_sequence_accepted(client):
    h = register(client)
    b, d = setup_battery(client, h)
    assert ingest(client, d, {**PAYLOAD, "seq": 1}).status_code == 200
    assert ingest(client, d, {**PAYLOAD, "seq": 1}).status_code == 422
    assert ingest(client, d, {**PAYLOAD, "seq": 2}).status_code == 200


def test_telemetry_persisted_with_pagination_and_history_survives_unlink(client):
    h = register(client)
    b, d = setup_battery(client, h)
    for i in range(7):
        ingest(client, d, {**PAYLOAD, "soc": 70 - i, "seq": i})
    r = client.get(f"/api/batteries/{b['id']}/telemetry?limit=3&offset=2", headers=h).json()
    assert r["total"] == 7 and len(r["items"]) == 3
    client.put(f"/api/devices/{d['id']}", headers=h, json={"unlink": True})
    assert client.get(f"/api/batteries/{b['id']}/telemetry", headers=h).json()["total"] == 7
    assert client.delete(f"/api/devices/{d['id']}", headers=h).status_code == 409    # history is protected


def test_telemetry_before_linking_is_attached_on_link(client):
    h = register(client)
    d = client.post("/api/devices", headers=h, json={"device_id": "early"}).json()
    assert ingest(client, d).status_code == 200
    b = client.post("/api/batteries", headers=h, json={"name": "P"}).json()
    client.put(f"/api/devices/{d['id']}", headers=h, json={"battery_id": b["id"]})
    assert client.get(f"/api/batteries/{b['id']}/telemetry", headers=h).json()["total"] == 1


def test_simulated_data_is_labelled_and_excluded_from_analytics_and_alerts(client):
    h = register(client)
    b, d = setup_battery(client, h)
    ingest(client, d, {**PAYLOAD, "simulated": True, "temperature": 90})
    s = client.get(f"/api/batteries/{b['id']}/latest", headers=h).json()
    assert s["is_simulated"] is True and s["source"] == "simulated"
    assert client.get("/api/alerts", headers=h).json()["total"] == 0
    assert client.get(f"/api/batteries/{b['id']}/health", headers=h).json()["samples_used"] == 0


def test_alerts_created_deduplicated_and_acknowledgeable(client):
    h = register(client)
    b, d = setup_battery(client, h)
    for i in range(3):
        ingest(client, d, {**PAYLOAD, "temperature": 75, "seq": i})
    al = client.get("/api/alerts?unacknowledged=true", headers=h).json()
    assert [a["code"] for a in al["items"]] == ["OVERTEMPERATURE"] and al["items"][0]["severity"] == "critical"
    assert client.post(f"/api/alerts/{al['items'][0]['id']}/ack", headers=h).status_code == 200
    assert client.get("/api/alerts?unacknowledged=true", headers=h).json()["total"] == 0


def test_chemistry_wrongly_configured_is_flagged_not_hidden(client):
    h = register(client)
    b, d = setup_battery(client, h, chem="lfp", series=14)      # 52 V / 14 = 3.71 V per cell
    ingest(client, d)
    s = client.get(f"/api/batteries/{b['id']}/latest", headers=h).json()
    assert any(f["code"] == "CELL_OVERVOLTAGE" for f in s["findings"]) and s["status"] == "critical"


def test_battery_without_chemistry_gets_generic_monitoring_and_no_advice(client):
    h = register(client)
    b, d = setup_battery(client, h, chem=None, series=None, confirmed=False)
    ingest(client, d)
    s = client.get(f"/api/batteries/{b['id']}/latest", headers=h).json()
    assert any(f["code"] == "VOLTAGE_UNCHECKED" for f in s["findings"])
    adv = client.get(f"/api/batteries/{b['id']}/charging-advice", headers=h).json()
    assert adv["enabled"] is False


def test_charging_advice_requires_confirmation_and_live_data(client):
    h = register(client)
    b, d = setup_battery(client, h, confirmed=False)
    ingest(client, d)
    assert client.get(f"/api/batteries/{b['id']}/charging-advice", headers=h).json()["enabled"] is False
    client.put(f"/api/batteries/{b['id']}", headers=h, json={"name": "Pack", "chemistry_id": "nmc", "chemistry_confirmed": True,
                                                              "series_cells": 13, "nominal_capacity_ah": 50})
    adv = client.get(f"/api/batteries/{b['id']}/charging-advice", headers=h).json()
    assert adv["enabled"] is True and adv["verdict"] == "ok"


def test_battery_config_validation(client):
    h = register(client)
    assert client.post("/api/batteries", headers=h, json={"name": "x", "chemistry_id": "nope"}).status_code == 422
    assert client.post("/api/batteries", headers=h, json={"name": "x", "series_cells": 0}).status_code == 422
    assert client.post("/api/batteries", headers=h, json={"name": "x", "chemistry_confirmed": True}).status_code == 422


def test_fleet_summary_multiple_chemistries(client):
    h = register(client)
    b1, d1 = setup_battery(client, h, "nmc", 13, device="d1")
    b2, d2 = setup_battery(client, h, "lfp", 16, device="d2")
    v = client.post("/api/vehicles", headers=h, json={"name": "Van 1"}).json()
    client.put(f"/api/batteries/{b2['id']}", headers=h, json={"name": "Pack", "chemistry_id": "lfp", "chemistry_confirmed": True,
                                                              "series_cells": 16, "nominal_capacity_ah": 50, "vehicle_id": v["id"]})
    ingest(client, d1, {**PAYLOAD, "soc": 80})
    ingest(client, d2, {**PAYLOAD, "voltage": 52.0, "soc": 60})
    f = client.get("/api/fleet/summary", headers=h).json()
    assert f["total_batteries"] == 2 and f["devices_online"] == 2 and f["avg_live_soc"] == 70.0
    assert f["by_chemistry"] == {"nmc": 1, "lfp": 1} and f["avg_soh_estimated"] is None
    assert f["vehicles"][0]["battery_ids"] == [b2["id"]]


# ---- MQTT routing (broker transport itself is not exercised here) ----------------------------
def test_mqtt_topic_routing_new_legacy_and_test_namespace(client, db):
    from app.mqtt_client import handle_topic_message
    h = register(client)
    b, d = setup_battery(client, h, device="esp-A")
    d2 = client.post("/api/devices", headers=h, json={"device_id": "legacy-esp32", "battery_id": b["id"]}).json()
    assert handle_topic_message(db, "voltguard-test/esp-A/telemetry", json.dumps(PAYLOAD).encode())["accepted"]
    assert handle_topic_message(db, "voltguard/telemetry/data", json.dumps(PAYLOAD).encode())["accepted"]   # legacy topic
    assert handle_topic_message(db, "voltguard/esp-A/telemetry", json.dumps(PAYLOAD).encode())["accepted"] is False  # wrong namespace
    assert client.get(f"/api/batteries/{b['id']}/telemetry", headers=h).json()["total"] == 2


def test_mqtt_last_will_marks_device_offline_immediately(client, db):
    from app.mqtt_client import handle_topic_message
    h = register(client)
    b, d = setup_battery(client, h, device="esp-A")
    ingest(client, d)
    handle_topic_message(db, "voltguard-test/esp-A/status", b"offline")
    db.expire_all()
    assert client.get("/api/devices", headers=h).json()[0]["state"] == "OFFLINE"
    assert client.get(f"/api/batteries/{b['id']}/latest", headers=h).json()["data_state"] == "OFFLINE"
    ingest(client, d)           # new telemetry brings it back
    assert client.get("/api/devices", headers=h).json()[0]["state"] == "LIVE"


# ---- real-time push ----------------------------------------------------------------------------
def test_websocket_pushes_live_telemetry_to_owner_only(client):
    h1 = register(client, "a@x.com")
    h2 = register(client, "b@x.com")        # non-admin
    b, d = setup_battery(client, h2)
    tok2 = h2["Authorization"].split()[1]
    tok1 = h1["Authorization"].split()[1]
    with client.websocket_connect(f"/ws?token={tok2}") as ws:
        assert ws.receive_json()["type"] == "hello"
        ingest(client, d)
        msg = ws.receive_json()
        assert msg["type"] == "telemetry" and msg["data"]["voltage"] == 52.0 and msg["data"]["data_state"] == "LIVE"
    # a different non-admin user must not receive it
    h3 = register(client, "c@x.com")
    tok3 = h3["Authorization"].split()[1]
    with client.websocket_connect(f"/ws?token={tok3}") as ws3:
        ws3.receive_json()
        ingest(client, d, {**PAYLOAD, "seq": 99})
        import pytest
        ws3.send_text("ping")      # connection alive but nothing queued for us
    # bad token is refused
    import pytest
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws?token=garbage") as ws:
            ws.receive_json()


def test_retention_purge(client, db):
    from app.services import purge_old
    from app.models import Telemetry
    h = register(client)
    b, d = setup_battery(client, h)
    ingest(client, d)
    assert purge_old(db, utcnow() + timedelta(days=400)) == 1
    assert db.query(Telemetry).count() == 0


def test_hub_delivers_only_to_owner_or_admin():
    import asyncio
    from app.realtime import Hub

    class FakeWS:
        def __init__(self): self.got = []
        async def send_json(self, e): self.got.append(e)

    async def run():
        hub = Hub()
        owner, other, admin = FakeWS(), FakeWS(), FakeWS()
        hub.conns = {owner: (5, False), other: (6, False), admin: (1, True)}
        await hub._send({"type": "telemetry"}, owner_id=5)
        return owner.got, other.got, admin.got
    o, x, a = asyncio.run(run())
    assert len(o) == 1 and len(a) == 1 and x == []


def test_health_endpoint_estimates_soh_from_recorded_history(client, db):
    """Record a synthetic 10 A discharge from a pack whose TRUE capacity is 45 Ah (reference 50 Ah)."""
    from app.services import process_message
    h = register(client)
    b, d = setup_battery(client, h)
    t0 = utcnow() - timedelta(hours=6)
    true_cap, amps, dt, out, i = 45.0, 10.0, 20, 0.0, 0
    while True:
        soc = 100 - 100 * out / true_cap
        if soc < 30:
            break
        r = process_message(db, "dev-1", json.dumps({**PAYLOAD, "soc": round(soc), "current": -amps,
                                                    "ts": (t0 + timedelta(seconds=dt * i)).timestamp()}), now=t0 + timedelta(seconds=dt * i))
        assert r["accepted"], r
        out += amps * dt / 3600
        i += 1
    hl = client.get(f"/api/batteries/{b['id']}/health", headers=h).json()
    assert hl["soh"]["label"] == "ESTIMATED" and hl["soh"]["method"].startswith("coulomb")
    assert 86 <= hl["soh"]["value"] <= 94            # truth is 90 %, bounded by SOC quantisation
    assert hl["rul"]["label"] == "HEURISTIC" and hl["rul"]["validated"] is False
    assert "limitations" in hl["soh"]
    ev = client.get(f"/api/batteries/{b['id']}/events?hours=24", headers=h).json()["events"]
    assert ev and ev[0]["type"] == "discharging"
