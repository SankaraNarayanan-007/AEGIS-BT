"""Telemetry normalisation and validation.

Accepts the canonical VoltGuard JSON, the legacy ESP32 firmware JSON, and common
aliases, so other BMS gateways can publish without custom code. Values are
expected in SI-style units already (V, A, Ah, degC, %). The backend never applies
the JBD raw-value scale factors: if a gateway forwards raw JBD counts it must
convert them (the bundled firmware already does).
"""
import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

ALIASES = {
    "voltage": ("voltage", "pack_voltage", "pack_v", "voltage_v", "v"),
    "current": ("current", "pack_current", "current_a", "i"),
    "soc": ("soc", "rsoc", "soc_pct", "state_of_charge"),
    "temperature": ("temperature", "temp", "temp_c", "temperature_c"),
    # NOTE: legacy firmware publishes the BMS *residual* capacity under "capacityAh".
    "residual_ah": ("capacityAh", "residual_capacity_ah", "residual_ah"),
    "nominal_ah": ("nominalCapacityAh", "nominal_capacity_ah", "nominal_ah"),
    "cycles": ("cycles", "cycle_count"),
    "chg_mos": ("chgMos", "chg_mos", "charge_mos"),
    "dis_mos": ("disMos", "dis_mos", "discharge_mos"),
    "balancing": ("balState", "balancing", "balance"),
    "protection_raw": ("protection", "protection_raw"),
    "status": ("status",),
    "seq": ("seq", "sequence"),
    "ts": ("ts", "timestamp", "time"),
    "fw": ("fw", "fw_version", "firmware"),
}
EXTRA_KEYS = {"ntc": ("ntc", "ntc_c", "temps"), "cell_voltages": ("cell_voltages", "cells_v", "cellVoltages"),
              "cells": ("cells", "series_cells", "n_cells"), "ambient_c": ("ambient_c", "dht22_temp_c"),
              "humidity": ("humidity", "dht22_humidity")}


class IngestError(ValueError):
    pass


@dataclass
class Reading:
    voltage: float
    current: float | None = None
    soc: float | None = None
    temperature: float | None = None
    residual_ah: float | None = None
    nominal_ah: float | None = None
    cycles: int | None = None
    chg_mos: bool | None = None
    dis_mos: bool | None = None
    balancing: bool | None = None
    protection_raw: int | None = None
    status: str | None = None
    seq: int | None = None
    fw: str = ""
    simulated: bool = False
    ts: datetime = None
    time_source: str = "server"
    delayed: bool = False
    extra: dict = field(default_factory=dict)


def _pick(d: dict, names):
    for n in names:
        if n in d and d[n] is not None:
            return d[n]
    return None


def _num(v, name, lo, hi):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        if isinstance(v, str):
            try:
                v = float(v)
            except ValueError:
                raise IngestError(f"{name} is not a number")
        else:
            raise IngestError(f"{name} is not a number")
    if not math.isfinite(v):
        raise IngestError(f"{name} is not finite")
    if not lo <= v <= hi:
        raise IngestError(f"{name}={v} outside plausible range [{lo}, {hi}]")
    return float(v)


def _bool(v, name):
    if isinstance(v, bool):
        return v
    if v in (0, 1):
        return bool(v)
    raise IngestError(f"{name} must be boolean")


def parse_ts(v, now: datetime):
    """Return (datetime, source, delayed). Implausible device clocks fall back to server time."""
    if v is None:
        return now, "server", False
    try:
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            if v > 1e12:  # milliseconds
                v = v / 1000.0
            dt = datetime.fromtimestamp(v, tz=timezone.utc)
        elif isinstance(v, str):
            dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        else:
            return now, "server", False
    except (ValueError, OverflowError, OSError):
        return now, "server", False
    if dt > now + timedelta(minutes=5) or dt < now - timedelta(days=365):
        return now, "server", False   # e.g. an un-synced RTC reporting 1970
    return dt, "device", (now - dt) > timedelta(seconds=60)


def normalize(payload, now: datetime | None = None) -> Reading:
    now = now or datetime.now(timezone.utc)
    if isinstance(payload, (bytes, bytearray)):
        try:
            payload = payload.decode("utf-8")
        except UnicodeDecodeError:
            raise IngestError("payload is not valid UTF-8")
    if isinstance(payload, str):
        if len(payload) > 20000:
            raise IngestError("payload too large")
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError as e:
            raise IngestError(f"malformed JSON: {e.msg}")
    if not isinstance(payload, dict):
        raise IngestError("payload must be a JSON object")

    g = {k: _pick(payload, names) for k, names in ALIASES.items()}
    if g["voltage"] is None:
        raise IngestError("voltage is required")
    r = Reading(voltage=_num(g["voltage"], "voltage", 0.0, 1500.0))
    if g["current"] is not None:
        r.current = _num(g["current"], "current", -5000, 5000)
    if g["soc"] is not None:
        r.soc = _num(g["soc"], "soc", 0, 100)
    if g["temperature"] is not None:
        r.temperature = _num(g["temperature"], "temperature", -60, 200)
    if g["residual_ah"] is not None:
        r.residual_ah = _num(g["residual_ah"], "residual capacity", 0, 20000)
    if g["nominal_ah"] is not None:
        r.nominal_ah = _num(g["nominal_ah"], "nominal capacity", 0, 20000)
    if g["cycles"] is not None:
        r.cycles = int(_num(g["cycles"], "cycles", 0, 1_000_000))
    for key in ("chg_mos", "dis_mos", "balancing"):
        if g[key] is not None:
            setattr(r, key, _bool(g[key], key))
    if g["protection_raw"] is not None:
        r.protection_raw = int(_num(g["protection_raw"], "protection", 0, 0xFFFF))
    if g["status"] is not None:
        r.status = str(g["status"])[:300]
    if g["seq"] is not None:
        r.seq = int(_num(g["seq"], "seq", 0, 2**31 - 1))
    r.fw = str(g["fw"] or "")[:40]
    r.simulated = payload.get("simulated") is True

    ex = {k: _pick(payload, names) for k, names in EXTRA_KEYS.items()}
    if ex["ntc"] is not None:
        if not isinstance(ex["ntc"], list) or len(ex["ntc"]) > 32:
            raise IngestError("ntc must be a list (max 32)")
        r.extra["ntc"] = [_num(x, "ntc", -60, 200) for x in ex["ntc"]]
        if r.temperature is None and r.extra["ntc"]:
            r.temperature = sum(r.extra["ntc"]) / len(r.extra["ntc"])
    if ex["cell_voltages"] is not None:
        cv = ex["cell_voltages"]
        if not isinstance(cv, list) or not 1 <= len(cv) <= 400:
            raise IngestError("cell_voltages must be a list of 1..400 values")
        r.extra["cell_voltages"] = [_num(x, "cell voltage", 0, 20) for x in cv]
    if ex["cells"] is not None:
        r.extra["cells"] = int(_num(ex["cells"], "cells", 1, 400))
    if ex["ambient_c"] is not None:
        r.extra["ambient_c"] = _num(ex["ambient_c"], "ambient_c", -60, 100)
    if ex["humidity"] is not None:
        r.extra["humidity"] = _num(ex["humidity"], "humidity", 0, 100)
    r.ts, r.time_source, r.delayed = parse_ts(g["ts"], now)
    return r
