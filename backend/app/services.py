"""Ingest pipeline + snapshot building shared by MQTT, HTTP ingest and the API."""
import json
import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, delete
from sqlalchemy.orm import Session

from . import analytics as an
from .config import settings
from .ingest import IngestError, normalize
from .models import (Alert, AuditLog, Battery, ChemistryProfile, Device, RejectedMessage, Telemetry, utcnow)
from .realtime import hub

log = logging.getLogger("voltguard.ingest")
DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def audit(db: Session, user_id, action, target="", detail=""):
    db.add(AuditLog(user_id=user_id, action=action, target=target[:120], detail=detail[:2000]))


def reject(db: Session, device_id, topic, reason, raw):
    if isinstance(raw, (bytes, bytearray)):
        raw = raw[:2000].decode("utf-8", "replace")
    db.add(RejectedMessage(device_id=str(device_id)[:80], topic=(topic or "")[:200], reason=reason[:300], raw=str(raw)[:2000]))
    db.commit()
    log.warning("rejected message device=%s reason=%s", device_id, reason)
    return {"accepted": False, "reason": reason}


def process_message(db: Session, device_id: str, payload, topic: str = "", now: datetime | None = None) -> dict:
    """Validate, persist and broadcast one telemetry message. Never raises for bad input."""
    now = now or utcnow()
    if not DEVICE_ID_RE.match(device_id or ""):
        return reject(db, device_id, topic, "invalid device id", payload)
    dev = db.scalar(select(Device).where(Device.device_id == device_id))
    if dev is None:
        return reject(db, device_id, topic, "unregistered device (register it in the web app first)", payload)
    try:
        r = normalize(payload, now)
    except IngestError as e:
        return reject(db, device_id, topic, str(e), payload)

    if r.seq is not None:
        last = db.scalar(select(Telemetry).where(Telemetry.device_pk == dev.id).order_by(Telemetry.id.desc()).limit(1))
        if last and last.seq == r.seq and (now - last.received_at).total_seconds() < 10:
            return reject(db, device_id, topic, "duplicate message (same sequence number)", payload)

    row = Telemetry(device_pk=dev.id, battery_id=dev.battery_id, ts=r.ts, received_at=now, time_source=r.time_source,
                    delayed=r.delayed, source="simulated" if r.simulated else "measured", seq=r.seq,
                    voltage=r.voltage, current=r.current, soc=r.soc, temperature=r.temperature,
                    residual_ah=r.residual_ah, nominal_ah=r.nominal_ah, cycles=r.cycles, chg_mos=r.chg_mos,
                    dis_mos=r.dis_mos, balancing=r.balancing, protection_raw=r.protection_raw,
                    status=r.status, extra=r.extra)
    db.add(row)
    prev_state = dev.last_state
    dev.last_seen = now
    dev.forced_offline = False
    dev.last_state = "LIVE"
    if r.fw:
        dev.fw_version = r.fw
    db.commit()

    result = {"accepted": True, "telemetry_id": row.id, "delayed": r.delayed, "time_source": r.time_source}
    if dev.battery_id:
        bat = db.get(Battery, dev.battery_id)
        snap = build_snapshot(db, bat, now=now)
        if not r.simulated:
            create_alerts(db, bat, snap["findings"], now)
        hub.publish({"type": "telemetry", "battery_id": bat.id, "data": snap}, bat.owner_id)
        if prev_state != "LIVE":
            hub.publish({"type": "device_state", "device_id": dev.device_id, "battery_id": bat.id, "state": "LIVE"}, bat.owner_id)
    return result


def get_profile_params(db: Session, bat: Battery):
    if not bat.chemistry_id:
        return None
    p = db.get(ChemistryProfile, bat.chemistry_id)
    return p.params if p else None


def latest_row(db: Session, battery_id: int):
    return db.scalar(select(Telemetry).where(Telemetry.battery_id == battery_id).order_by(Telemetry.ts.desc(), Telemetry.id.desc()).limit(1))


def row_to_reading(row: Telemetry) -> dict:
    ex = row.extra or {}
    return {"voltage": row.voltage, "current": row.current, "soc": row.soc, "temperature": row.temperature,
            "chg_mos": row.chg_mos, "dis_mos": row.dis_mos, "protection_raw": row.protection_raw,
            "status": row.status, "cell_voltages": ex.get("cell_voltages"), "cells": ex.get("cells")}


def build_snapshot(db: Session, bat: Battery, now: datetime | None = None) -> dict:
    now = now or utcnow()
    dev = db.scalar(select(Device).where(Device.battery_id == bat.id).order_by(Device.last_seen.desc().nullslast()).limit(1))
    row = latest_row(db, bat.id)
    profile = get_profile_params(db, bat)
    base = {"battery_id": bat.id, "name": bat.name, "chemistry_id": bat.chemistry_id,
            "chemistry_confirmed": bat.chemistry_confirmed,
            "chemistry_validated": bool(bat.chemistry and bat.chemistry.validated),
            "device_id": dev.device_id if dev else None, "server_time": now.isoformat()}
    if not row:
        return {**base, "has_data": False, "data_state": device_data_state_for(dev, now), "findings": [], "status": "unknown"}
    series = bat.series_cells or (row.extra or {}).get("cells")
    nominal = bat.nominal_capacity_ah or row.nominal_ah
    reading = row_to_reading(row)
    findings = an.evaluate_safety(profile, series_cells=bat.series_cells, nominal_ah=nominal, reading=reading,
                                  chemistry_known=bool(profile))
    last_seen = dev.last_seen if dev else row.received_at
    state = effective_state(dev, now) if dev else an.device_data_state(last_seen, now, settings.stale_after_s, settings.offline_after_s)
    cv = reading["cell_voltages"]
    cell_v = None
    if cv:
        cell_v = {"min": min(cv), "max": max(cv), "spread_mv": round((max(cv) - min(cv)) * 1000, 1), "basis": "MEASURED"}
    elif series:
        cell_v = {"avg": round(row.voltage / series, 4), "basis": "CALCULATED (pack voltage / series cells)"}
    power = round(row.voltage * row.current, 1) if row.current is not None else None
    return {**base, "has_data": True,
            "data_state": state,                       # LIVE / STALE / OFFLINE (freshness)
            "source": row.source,                      # measured | simulated
            "is_simulated": row.source == "simulated",
            "age_s": round((now - (last_seen or row.received_at)).total_seconds(), 1),
            "ts": row.ts.isoformat(), "received_at": row.received_at.isoformat(), "time_source": row.time_source,
            "delayed": row.delayed, "fw_version": dev.fw_version if dev else "",
            "legacy_firmware": row.protection_raw is None and bool(row.status) and not (dev and dev.fw_version),
            "voltage": row.voltage, "current": row.current, "soc": row.soc, "temperature": row.temperature,
            "power_w": power, "residual_ah": row.residual_ah, "nominal_ah_reported": row.nominal_ah,
            "nominal_ah_used": nominal, "cycles": row.cycles, "chg_mos": row.chg_mos, "dis_mos": row.dis_mos,
            "balancing": row.balancing, "protection_flags": an.decode_protection(row.protection_raw),
            "ntc": (row.extra or {}).get("ntc"), "ambient_c": (row.extra or {}).get("ambient_c"),
            "humidity": (row.extra or {}).get("humidity"),
            "series_cells_used": series, "cell_voltage": cell_v, "cell_voltages": cv,
            "limits": ({k: profile.get(k) for k in ("v_cell_min", "v_cell_max", "temp_chg_min", "temp_chg_max",
                                                    "temp_dis_min", "temp_dis_max", "max_charge_c", "max_discharge_c")}
                       if profile else None),
            "operating_state": an.operating_state(row.current), "c_rate": an.c_rates(row.current, nominal),
            "findings": findings, "status": an.overall_status(findings),
            "provenance": {"voltage": "MEASURED", "current": "MEASURED", "soc": "MEASURED (BMS-reported)",
                           "temperature": "MEASURED", "power_w": "CALCULATED", "c_rate": "CALCULATED",
                           "findings": "DETERMINISTIC RULES from chemistry profile"}}


def effective_state(dev, now):
    if dev is None or dev.forced_offline:
        return "OFFLINE"
    return an.device_data_state(dev.last_seen, now, settings.stale_after_s, settings.offline_after_s)


def device_data_state_for(dev, now):
    return effective_state(dev, now)


def create_alerts(db: Session, bat: Battery, findings, now):
    since = now - timedelta(minutes=settings.alert_dedupe_minutes)
    made = []
    for f in findings:
        if f["severity"] not in ("warning", "critical"):
            continue
        exists = db.scalar(select(Alert.id).where(Alert.battery_id == bat.id, Alert.code == f["code"], Alert.created_at >= since).limit(1))
        if not exists:
            a = Alert(battery_id=bat.id, code=f["code"], severity=f["severity"], message=f["message"][:400], created_at=now)
            db.add(a)
            made.append(a)
    if made:
        db.commit()
        for a in made:
            hub.publish({"type": "alert", "battery_id": bat.id, "alert": {"id": a.id, "code": a.code, "severity": a.severity, "message": a.message}}, bat.owner_id)
    return made


def check_devices(db: Session, now: datetime | None = None) -> list[dict]:
    """Detect state changes (LIVE -> STALE -> OFFLINE) and raise offline alerts."""
    now = now or utcnow()
    changes = []
    for dev in db.scalars(select(Device)).all():
        new = effective_state(dev, now)
        if new != dev.last_state:
            old, dev.last_state = dev.last_state, new
            changes.append({"device_id": dev.device_id, "from": old, "to": new})
            bat = db.get(Battery, dev.battery_id) if dev.battery_id else None
            if bat:
                hub.publish({"type": "device_state", "device_id": dev.device_id, "battery_id": bat.id, "state": new}, bat.owner_id)
                if new == "OFFLINE" and dev.last_seen is not None:
                    create_alerts(db, bat, [{"code": "DEVICE_OFFLINE", "severity": "warning",
                                             "message": f"Device {dev.device_id} stopped sending telemetry. Showing last known values as OFFLINE."}], now)
    db.commit()
    return changes


def purge_old(db: Session, now: datetime | None = None) -> int:
    now = now or utcnow()
    cutoff = now - timedelta(days=settings.retention_days)
    res = db.execute(delete(Telemetry).where(Telemetry.ts < cutoff))
    db.execute(delete(RejectedMessage).where(RejectedMessage.received_at < cutoff))
    db.commit()
    return res.rowcount or 0
