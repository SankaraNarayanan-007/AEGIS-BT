import json
import math
from datetime import datetime, timedelta, timezone

import pytest
from app import analytics as an
from app.ingest import IngestError, normalize

NOW = datetime(2026, 11, 9, 12, 0, 0, tzinfo=timezone.utc)

LEGACY = {"voltage": 52.31, "temperature": 28.4, "soc": 76, "current": -12.5, "cycles": 140, "capacityAh": 38.0,
          "nominalCapacityAh": 50.0, "chgMos": True, "disMos": True, "balState": False, "status": "NORMAL"}


def test_legacy_firmware_payload_maps_correctly_and_is_not_rescaled():
    r = normalize(json.dumps(LEGACY), NOW)
    assert r.voltage == 52.31 and r.current == -12.5          # already converted by firmware: untouched
    assert r.residual_ah == 38.0 and r.nominal_ah == 50.0     # capacityAh is RESIDUAL, not nominal
    assert r.time_source == "server" and r.protection_raw is None


def test_generic_aliases_ntc_and_cells():
    r = normalize({"pack_voltage": 400.1, "pack_current": 3, "soc_pct": 55, "ntc": [30, 32], "cell_voltages": [3.7, 3.71]}, NOW)
    assert r.voltage == 400.1 and r.temperature == 31 and r.extra["cell_voltages"] == [3.7, 3.71]


@pytest.mark.parametrize("bad", [b"not json", b"[1,2]", b'{"soc": 50}', b'{"voltage": "abc"}', b'{"voltage": NaN}',
                                 b'{"voltage": 52, "soc": 140}', b'{"voltage": 52, "temperature": 900}',
                                 b'{"voltage": 52, "chgMos": "yes"}', b"\xff\xfe", b'{"voltage": 52, "ntc": "x"}'])
def test_malformed_payloads_raise_ingest_error(bad):
    with pytest.raises(IngestError):
        normalize(bad, NOW)


def test_timestamps_device_server_delayed_and_implausible():
    ok = normalize({"voltage": 50, "ts": NOW.timestamp() - 5}, NOW)
    assert ok.time_source == "device" and not ok.delayed
    late = normalize({"voltage": 50, "ts": NOW.timestamp() - 600}, NOW)
    assert late.time_source == "device" and late.delayed
    unsynced = normalize({"voltage": 50, "ts": 12345}, NOW)         # RTC reporting 1970
    assert unsynced.time_source == "server" and unsynced.ts == NOW
    future = normalize({"voltage": 50, "ts": NOW.timestamp() + 86400}, NOW)
    assert future.time_source == "server"


def test_missing_temperature_is_never_invented():
    assert normalize({"voltage": 50}, NOW).temperature is None


# ---- capacity-based SOH on synthetic data with KNOWN capacity -------------------------
def synth_discharge(true_cap_ah, amps, soc_start=100, soc_end=30, dt=2.0):
    rows, t, charge_out = [], NOW, 0.0
    while True:
        soc = soc_start - 100.0 * charge_out / true_cap_ah
        if soc < soc_end:
            break
        rows.append((t, -amps, round(soc)))                  # BMS reports integer SOC
        charge_out += amps * dt / 3600.0
        t += timedelta(seconds=dt)
    return rows


@pytest.mark.parametrize("true_cap", [50.0, 45.0, 38.5])
def test_capacity_estimate_recovers_known_capacity_within_stated_uncertainty(true_cap):
    obs = an.capacity_observations(synth_discharge(true_cap, 10.0))
    assert len(obs) == 1
    o = obs[0]
    assert abs(o["capacity_ah"] - true_cap) / true_cap <= o["rel_uncertainty"] * 1.1
    soh = an.estimate_soh(obs, 50.0)
    assert soh["label"] == "ESTIMATED" and abs(soh["value"] - true_cap / 50 * 100) < 3.5


def test_soh_unavailable_without_observation_or_reference():
    assert an.estimate_soh([], 50)["value"] is None
    assert an.estimate_soh([], 50)["label"] == "UNAVAILABLE"
    obs = an.capacity_observations(synth_discharge(50, 10))
    assert an.estimate_soh(obs, None)["value"] is None
    short = an.capacity_observations(synth_discharge(50, 10, soc_start=100, soc_end=90))
    assert short == []                                       # <20% SOC swing is not a usable observation


def test_observation_split_on_gap_and_direction_change():
    rows = synth_discharge(50, 10)
    rows2 = [(t + timedelta(seconds=3600 * 5), c, s) for t, c, s in synth_discharge(50, 10)]
    assert len(an.capacity_observations(rows + rows2)) == 2


def test_rul_is_labelled_heuristic_and_requires_confirmed_chemistry():
    from app.chemistry import BUILTIN_PROFILES, validate_params
    p = validate_params(BUILTIN_PROFILES["lfp"]["params"])
    assert an.estimate_rul(None, 100, p, False)["value_cycles"] is None
    r = an.estimate_rul({"value": 95.0}, 500, p, True)
    assert r["label"] == "HEURISTIC" and r["validated"] is False and r["value_cycles"] == int((95 - 80) / (5 / 500))


# ---- event segmentation ----------------------------------------------------------------
def test_event_segmentation_charge_rest_discharge_with_flags():
    t0, rows = NOW, []
    def add(n, cur, soc0, soc1):
        nonlocal t0
        for i in range(n):
            rows.append((t0, cur, soc0 + (soc1 - soc0) * i / max(n - 1, 1), 30.0))
            t0 += timedelta(seconds=2)
    add(60, 40.0, 20, 60)      # 0.8C on 50 Ah: fast charge for NMC (fast_charge_c .7)
    add(40, 0.0, 60, 60)       # rest
    add(60, -30.0, 60, 15)     # discharge ending at 15% => deep discharge
    ev = an.segment_events(rows, nominal_ah=50, fast_charge_c=0.7)
    assert [e["type"] for e in ev] == ["charging", "rest", "discharging"]
    assert "fast_charge" in ev[0]["flags"] and "deep_discharge" in ev[2]["flags"]
    assert ev[0]["peak_c"] == 0.8


def test_short_blip_below_min_duration_is_ignored():
    rows = [(NOW + timedelta(seconds=2 * i), 20.0, 50, 25) for i in range(5)]
    assert an.segment_events(rows, nominal_ah=50, min_duration_s=30) == []
