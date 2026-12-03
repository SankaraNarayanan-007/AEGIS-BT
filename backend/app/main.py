import asyncio
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
from fastapi import Depends, FastAPI, HTTPException, Header, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import analytics as an
from .chemistry import ProfileError, seed_profiles, validate_params
from .config import settings
from .db import Base, SessionLocal, engine, get_db
from .models import (Alert, AuditLog, Battery, ChemistryProfile, Device, RejectedMessage, Telemetry, User, Vehicle, utcnow)
from .mqtt_client import mqtt_service
from .realtime import hub
from .schemas import *
from .security import (check_device_token, client_ip, decode_token, get_current_user, hash_device_token, hash_password,
                       make_token, new_device_token, rate_limit, require_admin, verify_password)
from .services import (audit, build_snapshot, check_devices, create_alerts, effective_state, get_profile_params,
                       latest_row, process_message, purge_old)

log = logging.getLogger("voltguard")
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")


async def _monitor():
    n = 0
    while True:
        await asyncio.sleep(5)
        try:
            await asyncio.to_thread(_monitor_once, n)
        except Exception:
            log.exception("monitor loop error")
        n += 1


def _monitor_once(n):
    db = SessionLocal()
    try:
        check_devices(db)
        if n % 720 == 0:  # roughly hourly
            purge_old(db)
    finally:
        db.close()


@asynccontextmanager
async def lifespan(app):
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        seed_profiles(db)
    hub.loop = asyncio.get_running_loop()
    mqtt_service.start()
    task = asyncio.create_task(_monitor())
    yield
    task.cancel()
    mqtt_service.stop()


app = FastAPI(title="VoltGuard AI API", version="0.2.0", lifespan=lifespan,
              description="Chemistry-agnostic battery monitoring. Telemetry arrives via MQTT or HTTP ingest.")
if settings.cors_origins:
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["*"], allow_headers=["*"])


@app.exception_handler(Exception)
async def _unhandled(request, exc):
    log.exception("unhandled error on %s", request.url.path)
    return JSONResponse({"detail": "Internal server error"}, status_code=500)


def page(q, offset, limit):
    return q.offset(offset).limit(limit)


def own_battery(db, user, bid) -> Battery:
    b = db.get(Battery, bid)
    if not b or (b.owner_id != user.id and user.role != "admin"):
        raise HTTPException(404, "Battery not found")
    return b


def own_device(db, user, did) -> Device:
    d = db.get(Device, did)
    if not d or (d.owner_id != user.id and user.role != "admin"):
        raise HTTPException(404, "Device not found")
    return d


def user_out(u):
    return {"id": u.id, "email": u.email, "name": u.name, "role": u.role, "account_type": u.account_type}


# ------------------------------------------------------------------ auth
@app.post("/api/auth/register", status_code=201, tags=["auth"])
def register(body: RegisterIn, request: Request, db: Session = Depends(get_db)):
    rate_limit("reg:" + client_ip(request), 10, 3600)
    first = db.scalar(select(func.count(User.id))) == 0
    if not settings.allow_registration and not first:
        raise HTTPException(403, "Registration is disabled")
    email = body.email.lower()
    if db.scalar(select(User.id).where(User.email == email)):
        raise HTTPException(409, "Email already registered")
    u = User(email=email, name=body.name.strip(), password_hash=hash_password(body.password),
             role="admin" if first else "user", account_type=body.account_type)
    db.add(u)
    db.commit()
    audit(db, u.id, "register", email)
    db.commit()
    return {"token": make_token(u), "user": user_out(u)}


@app.post("/api/auth/login", tags=["auth"])
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)):
    rate_limit("login:" + client_ip(request), 10, 300)
    u = db.scalar(select(User).where(User.email == body.email.lower()))
    if not u or not verify_password(body.password, u.password_hash):
        audit(db, u.id if u else None, "login_failed", body.email.lower())
        db.commit()
        raise HTTPException(401, "Invalid email or password")
    audit(db, u.id, "login", u.email)
    db.commit()
    return {"token": make_token(u), "user": user_out(u)}


@app.get("/api/auth/me", tags=["auth"])
def me(user: User = Depends(get_current_user)):
    return user_out(user)


@app.post("/api/auth/change-password", tags=["auth"])
def change_password(body: PasswordChangeIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(400, "Current password is incorrect")
    user.password_hash = hash_password(body.new_password)
    audit(db, user.id, "password_changed", user.email)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ chemistry registry
def prof_out(p):
    return {"id": p.id, "name": p.name, "builtin": p.builtin, "validated": p.validated, "notes": p.notes, "params": p.params}


@app.get("/api/chemistry", tags=["chemistry"])
def list_chemistry(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return [prof_out(p) for p in db.scalars(select(ChemistryProfile).order_by(ChemistryProfile.name)).all()]


@app.post("/api/chemistry", status_code=201, tags=["chemistry"])
def create_chemistry(body: ProfileIn, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    if db.get(ChemistryProfile, body.id):
        raise HTTPException(409, "Profile id already exists")
    try:
        params = validate_params(body.params)
    except ProfileError as e:
        raise HTTPException(422, str(e))
    p = ChemistryProfile(id=body.id, name=body.name, builtin=False, validated=body.validated, notes=body.notes, params=params)
    db.add(p)
    audit(db, admin.id, "chemistry_create", p.id)
    db.commit()
    return prof_out(p)


@app.put("/api/chemistry/{pid}", tags=["chemistry"])
def update_chemistry(pid: str, body: ProfileUpdate, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    p = db.get(ChemistryProfile, pid)
    if not p:
        raise HTTPException(404, "Profile not found")
    if body.params is not None:
        try:
            p.params = validate_params(body.params)
        except ProfileError as e:
            raise HTTPException(422, str(e))
    if body.name is not None:
        p.name = body.name
    if body.validated is not None:
        p.validated = body.validated
    if body.notes is not None:
        p.notes = body.notes
    p.updated_at = utcnow()
    audit(db, admin.id, "chemistry_update", pid)
    db.commit()
    return prof_out(p)


@app.delete("/api/chemistry/{pid}", status_code=204, tags=["chemistry"])
def delete_chemistry(pid: str, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    p = db.get(ChemistryProfile, pid)
    if not p:
        raise HTTPException(404, "Profile not found")
    if p.builtin:
        raise HTTPException(400, "Built-in profiles cannot be deleted (edit or clone them instead)")
    if db.scalar(select(Battery.id).where(Battery.chemistry_id == pid).limit(1)):
        raise HTTPException(409, "Profile is in use by a battery")
    db.delete(p)
    audit(db, admin.id, "chemistry_delete", pid)
    db.commit()


# ------------------------------------------------------------------ vehicles
@app.get("/api/vehicles", tags=["fleet"])
def list_vehicles(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    q = select(Vehicle) if user.role == "admin" else select(Vehicle).where(Vehicle.owner_id == user.id)
    return [{"id": v.id, "name": v.name, "notes": v.notes, "owner_id": v.owner_id} for v in db.scalars(q).all()]


@app.post("/api/vehicles", status_code=201, tags=["fleet"])
def create_vehicle(body: VehicleIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    v = Vehicle(owner_id=user.id, name=body.name, notes=body.notes)
    db.add(v)
    db.commit()
    return {"id": v.id, "name": v.name, "notes": v.notes}


@app.delete("/api/vehicles/{vid}", status_code=204, tags=["fleet"])
def delete_vehicle(vid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    v = db.get(Vehicle, vid)
    if not v or (v.owner_id != user.id and user.role != "admin"):
        raise HTTPException(404, "Vehicle not found")
    for b in db.scalars(select(Battery).where(Battery.vehicle_id == vid)).all():
        b.vehicle_id = None
    db.delete(v)
    db.commit()


# ------------------------------------------------------------------ batteries
def bat_out(b):
    return {"id": b.id, "name": b.name, "battery_identifier": b.battery_identifier, "chemistry_id": b.chemistry_id,
            "chemistry_confirmed": b.chemistry_confirmed, "series_cells": b.series_cells, "parallel_cells": b.parallel_cells,
            "nominal_capacity_ah": b.nominal_capacity_ah, "vehicle_id": b.vehicle_id, "owner_id": b.owner_id}


def check_battery_refs(db, user, body: BatteryIn):
    if body.chemistry_id and not db.get(ChemistryProfile, body.chemistry_id):
        raise HTTPException(422, "Unknown chemistry profile")
    if body.chemistry_confirmed and not body.chemistry_id:
        raise HTTPException(422, "Select a chemistry before confirming it")
    if body.vehicle_id:
        v = db.get(Vehicle, body.vehicle_id)
        if not v or (v.owner_id != user.id and user.role != "admin"):
            raise HTTPException(422, "Unknown vehicle")


@app.get("/api/batteries", tags=["batteries"])
def list_batteries(all: bool = False, offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
                   user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    q = select(Battery).order_by(Battery.id)
    if not (all and user.role == "admin"):
        q = q.where(Battery.owner_id == user.id)
    return [bat_out(b) for b in db.scalars(page(q, offset, limit)).all()]


@app.post("/api/batteries", status_code=201, tags=["batteries"])
def create_battery(body: BatteryIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    check_battery_refs(db, user, body)
    b = Battery(owner_id=user.id, **body.model_dump())
    db.add(b)
    audit(db, user.id, "battery_create", body.name)
    db.commit()
    return bat_out(b)


@app.get("/api/batteries/{bid}", tags=["batteries"])
def get_battery(bid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return bat_out(own_battery(db, user, bid))


@app.put("/api/batteries/{bid}", tags=["batteries"])
def update_battery(bid: int, body: BatteryIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    b = own_battery(db, user, bid)
    check_battery_refs(db, user, body)
    for k, v in body.model_dump().items():
        setattr(b, k, v)
    audit(db, user.id, "battery_update", f"{b.id}:{b.name}")
    db.commit()
    return bat_out(b)


@app.delete("/api/batteries/{bid}", status_code=204, tags=["batteries"])
def delete_battery(bid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    b = own_battery(db, user, bid)
    for d in db.scalars(select(Device).where(Device.battery_id == bid)).all():
        d.battery_id = None
    # Telemetry history is kept (detached) rather than destroyed.
    for t in db.scalars(select(Telemetry).where(Telemetry.battery_id == bid)).all():
        t.battery_id = None
    for a in db.scalars(select(Alert).where(Alert.battery_id == bid)).all():
        db.delete(a)
    audit(db, user.id, "battery_delete", f"{b.id}:{b.name}")
    db.delete(b)
    db.commit()


@app.get("/api/batteries/{bid}/latest", tags=["batteries"])
def battery_latest(bid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return build_snapshot(db, own_battery(db, user, bid))


def _parse_dt(v, name):
    if v is None:
        return None
    try:
        d = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(422, f"{name} must be ISO-8601")
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


@app.get("/api/batteries/{bid}/telemetry", tags=["telemetry"])
def battery_telemetry(bid: int, start: str | None = None, end: str | None = None,
                      since_minutes: int | None = Query(None, ge=1, le=525600),
                      order: str = Query("asc", pattern="^(asc|desc)$"),
                      offset: int = Query(0, ge=0), limit: int = Query(500, ge=1, le=5000),
                      user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    own_battery(db, user, bid)
    q = select(Telemetry).where(Telemetry.battery_id == bid)
    if since_minutes:
        q = q.where(Telemetry.ts >= utcnow() - timedelta(minutes=since_minutes))
    if _parse_dt(start, "start"):
        q = q.where(Telemetry.ts >= _parse_dt(start, "start"))
    if _parse_dt(end, "end"):
        q = q.where(Telemetry.ts <= _parse_dt(end, "end"))
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    q = q.order_by(Telemetry.ts.asc() if order == "asc" else Telemetry.ts.desc(), Telemetry.id)
    rows = db.scalars(page(q, offset, limit)).all()
    return {"total": total, "offset": offset, "limit": limit, "items": [
        {"ts": r.ts.isoformat(), "voltage": r.voltage, "current": r.current, "soc": r.soc, "temperature": r.temperature,
         "residual_ah": r.residual_ah, "cycles": r.cycles, "source": r.source, "time_source": r.time_source} for r in rows]}


def _measured_rows(db, bid, days, cols, limit=50000):
    since = utcnow() - timedelta(days=days)
    q = (select(*cols).where(Telemetry.battery_id == bid, Telemetry.source == "measured", Telemetry.ts >= since)
         .order_by(Telemetry.ts).limit(limit))
    return db.execute(q).all()


@app.get("/api/batteries/{bid}/health", tags=["analytics"])
def battery_health(bid: int, days: int = Query(30, ge=1, le=365), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    b = own_battery(db, user, bid)
    rows = _measured_rows(db, bid, days, [Telemetry.ts, Telemetry.current, Telemetry.soc])
    obs = an.capacity_observations([(r[0], r[1], r[2]) for r in rows])
    last = latest_row(db, bid)
    ref = b.nominal_capacity_ah or (last.nominal_ah if last else None)
    soh = an.estimate_soh(obs, ref)
    prof = get_profile_params(db, b)
    rul = an.estimate_rul(soh, last.cycles if last else None, prof, b.chemistry_confirmed)
    soh["reference_source"] = "configured nominal capacity" if b.nominal_capacity_ah else "BMS-reported nominal capacity (unverified)"
    return {"battery_id": bid, "generated_at": utcnow().isoformat(), "window_days": days, "samples_used": len(rows),
            "soh": soh, "rul": rul,
            "capacity_observations": [{**o, "start": o["start"].isoformat(), "end": o["end"].isoformat()} for o in obs[-50:]],
            "note": "SOH here is capacity-based and ESTIMATED from coulomb counting; it is not a composite health index."}


@app.get("/api/batteries/{bid}/events", tags=["analytics"])
def battery_events(bid: int, hours: int = Query(24, ge=1, le=720), min_duration_s: float = Query(30, ge=1, le=3600),
                   max_gap_s: float = Query(60, ge=5, le=3600), deep_discharge_soc: float = Query(20, ge=0, le=100),
                   user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    b = own_battery(db, user, bid)
    rows = _measured_rows(db, bid, hours / 24.0, [Telemetry.ts, Telemetry.current, Telemetry.soc, Telemetry.temperature], 20000)
    last = latest_row(db, bid)
    prof = get_profile_params(db, b)
    ev = an.segment_events([tuple(r) for r in rows], nominal_ah=b.nominal_capacity_ah or (last.nominal_ah if last else None),
                           fast_charge_c=(prof or {}).get("fast_charge_c"), deep_discharge_soc=deep_discharge_soc,
                           min_duration_s=min_duration_s, max_gap_s=max_gap_s)
    for e in ev:
        e["start"], e["end"] = e["start"].isoformat(), e["end"].isoformat()
    return {"thresholds": {"min_duration_s": min_duration_s, "max_gap_s": max_gap_s, "deep_discharge_soc": deep_discharge_soc,
                           "current_deadband_a": an.CURRENT_DEADBAND_A}, "events": ev}


@app.get("/api/batteries/{bid}/charging-advice", tags=["analytics"])
def charging_advice(bid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    b = own_battery(db, user, bid)
    snap = build_snapshot(db, b)
    if not snap["has_data"]:
        return {"enabled": False, "items": [], "reason": "No telemetry yet."}
    if snap["data_state"] != "LIVE":
        return {"enabled": False, "items": [], "reason": f"Telemetry is {snap['data_state']}: advice is only given on live data."}
    return an.charging_advice(get_profile_params(db, b), b.chemistry_confirmed, snap["nominal_ah_used"], snap, snap["findings"])


# ------------------------------------------------------------------ devices & ingest
def dev_out(d, now=None):
    return {"id": d.id, "device_id": d.device_id, "name": d.name, "protocol": d.protocol, "battery_id": d.battery_id,
            "state": effective_state(d, now or utcnow()), "last_seen": d.last_seen.isoformat() if d.last_seen else None,
            "fw_version": d.fw_version, "owner_id": d.owner_id}


def _link(db, d, user, battery_id):
    b = own_battery(db, user, battery_id)
    d.battery_id = b.id
    for t in db.scalars(select(Telemetry).where(Telemetry.device_pk == d.id, Telemetry.battery_id.is_(None))).all():
        t.battery_id = b.id   # attach history recorded before the link


@app.get("/api/devices", tags=["devices"])
def list_devices(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    q = select(Device) if user.role == "admin" else select(Device).where(Device.owner_id == user.id)
    now = utcnow()
    return [dev_out(d, now) for d in db.scalars(q.order_by(Device.id)).all()]


@app.post("/api/devices", status_code=201, tags=["devices"])
def register_device(body: DeviceIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if db.scalar(select(Device.id).where(Device.device_id == body.device_id)):
        raise HTTPException(409, "device_id already registered")
    token = new_device_token()
    d = Device(device_id=body.device_id, owner_id=user.id, name=body.name, protocol=body.protocol, token_hash=hash_device_token(token))
    db.add(d)
    db.flush()
    if body.battery_id:
        _link(db, d, user, body.battery_id)
    audit(db, user.id, "device_register", body.device_id)
    db.commit()
    return {**dev_out(d), "token": token, "token_note": "Shown once. Used as X-Device-Token for HTTP ingest."}


@app.put("/api/devices/{did}", tags=["devices"])
def update_device(did: int, body: DeviceUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    d = own_device(db, user, did)
    if body.name is not None:
        d.name = body.name
    if body.unlink:
        d.battery_id = None
    elif body.battery_id is not None:
        _link(db, d, user, body.battery_id)
    audit(db, user.id, "device_update", d.device_id)
    db.commit()
    return dev_out(d)


@app.post("/api/devices/{did}/rotate-token", tags=["devices"])
def rotate_token(did: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    d = own_device(db, user, did)
    tok = new_device_token()
    d.token_hash = hash_device_token(tok)
    audit(db, user.id, "device_token_rotate", d.device_id)
    db.commit()
    return {"token": tok}


@app.delete("/api/devices/{did}", status_code=204, tags=["devices"])
def delete_device(did: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    d = own_device(db, user, did)
    if db.scalar(select(Telemetry.id).where(Telemetry.device_pk == d.id).limit(1)):
        raise HTTPException(409, "Device has stored telemetry, which is kept. Unlink it from its battery instead.")
    audit(db, user.id, "device_delete", d.device_id)
    db.delete(d)
    db.commit()


@app.post("/api/ingest/{device_id}", tags=["devices"])
def http_ingest(device_id: str, payload: dict, request: Request, x_device_token: str = Header(default=""),
                db: Session = Depends(get_db)):
    """Telemetry over HTTPS for any BMS/gateway that cannot use MQTT."""
    rate_limit("ingest:" + device_id, 120, 60)
    d = db.scalar(select(Device).where(Device.device_id == device_id))
    if not d or not x_device_token or not check_device_token(x_device_token, d.token_hash):
        raise HTTPException(401, "Invalid device or token")
    res = process_message(db, device_id, payload, "http")
    if not res["accepted"]:
        raise HTTPException(422, res["reason"])
    return res


# ------------------------------------------------------------------ alerts / fleet
@app.get("/api/alerts", tags=["alerts"])
def list_alerts(battery_id: int | None = None, unacknowledged: bool = False, offset: int = Query(0, ge=0),
                limit: int = Query(50, ge=1, le=200), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    q = select(Alert, Battery.name).join(Battery, Battery.id == Alert.battery_id)
    if user.role != "admin":
        q = q.where(Battery.owner_id == user.id)
    if battery_id:
        q = q.where(Alert.battery_id == battery_id)
    if unacknowledged:
        q = q.where(Alert.acknowledged_at.is_(None))
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.execute(page(q.order_by(Alert.created_at.desc()), offset, limit)).all()
    return {"total": total, "items": [{"id": a.id, "battery_id": a.battery_id, "battery": n, "code": a.code, "severity": a.severity,
                                       "message": a.message, "created_at": a.created_at.isoformat(),
                                       "acknowledged_at": a.acknowledged_at.isoformat() if a.acknowledged_at else None} for a, n in rows]}


@app.post("/api/alerts/{aid}/ack", tags=["alerts"])
def ack_alert(aid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    a = db.get(Alert, aid)
    if not a:
        raise HTTPException(404, "Alert not found")
    own_battery(db, user, a.battery_id)
    if not a.acknowledged_at:
        a.acknowledged_at, a.acknowledged_by = utcnow(), user.id
        db.commit()
    return {"ok": True}


@app.get("/api/fleet/summary", tags=["fleet"])
def fleet_summary(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    now = utcnow()
    bats = db.scalars(select(Battery).where(Battery.owner_id == user.id).order_by(Battery.id)).all()
    items, by_chem = [], {}
    live_soc, sohs = [], []
    for b in bats:
        s = build_snapshot(db, b, now)
        soh = None
        if s["has_data"]:
            rows = _measured_rows(db, b.id, 30, [Telemetry.ts, Telemetry.current, Telemetry.soc], 20000)
            h = an.estimate_soh(an.capacity_observations([tuple(r) for r in rows]), b.nominal_capacity_ah or s.get("nominal_ah_reported"))
            soh = h["value"]
        if s["has_data"] and s["data_state"] == "LIVE" and s.get("soc") is not None:
            live_soc.append(s["soc"])
        if soh is not None:
            sohs.append(soh)
        key = b.chemistry_id or "unspecified"
        by_chem[key] = by_chem.get(key, 0) + 1
        items.append({"battery_id": b.id, "name": b.name, "chemistry_id": b.chemistry_id, "vehicle_id": b.vehicle_id,
                      "data_state": s["data_state"], "is_simulated": s.get("is_simulated", False), "status": s["status"],
                      "soc": s.get("soc"), "voltage": s.get("voltage"), "temperature": s.get("temperature"),
                      "soh_estimated": soh})
    devs = db.scalars(select(Device).where(Device.owner_id == user.id)).all()
    states = [effective_state(d, now) for d in devs]
    crit = db.scalar(select(func.count(Alert.id)).join(Battery, Battery.id == Alert.battery_id)
                     .where(Battery.owner_id == user.id, Alert.severity == "critical", Alert.acknowledged_at.is_(None)))
    vehicles = db.scalars(select(Vehicle).where(Vehicle.owner_id == user.id)).all()
    return {"total_batteries": len(bats), "total_devices": len(devs),
            "devices_online": states.count("LIVE") + states.count("STALE"), "devices_offline": states.count("OFFLINE"),
            "avg_live_soc": round(sum(live_soc) / len(live_soc), 1) if live_soc else None,
            "avg_soh_estimated": round(sum(sohs) / len(sohs), 1) if sohs else None,
            "avg_soh_note": "Only batteries with a qualifying capacity observation are included (ESTIMATED).",
            "critical_alerts_open": crit or 0, "by_chemistry": by_chem, "batteries": items,
            "vehicles": [{"id": v.id, "name": v.name, "battery_ids": [b.id for b in bats if b.vehicle_id == v.id]} for v in vehicles]}


# ------------------------------------------------------------------ admin / system
@app.get("/api/system/status", tags=["system"])
def system_status(user: User = Depends(get_current_user)):
    out = {"mqtt_enabled": mqtt_service.enabled, "mqtt_connected": mqtt_service.connected,
           "telemetry_topic": f"{settings.mqtt_prefix}/<device_id>/telemetry",
           "status_topic": f"{settings.mqtt_prefix}/<device_id>/status",
           "legacy_topic": settings.legacy_topic, "legacy_device_id": settings.legacy_device_id,
           "stale_after_s": settings.stale_after_s, "offline_after_s": settings.offline_after_s}
    if user.role == "admin":
        out.update({"mqtt_host": settings.mqtt_host, "mqtt_port": settings.mqtt_port, "mqtt_tls": settings.mqtt_tls,
                    "mqtt_messages_received": mqtt_service.messages_received, "mqtt_last_error": mqtt_service.last_error,
                    "retention_days": settings.retention_days})
    return out


@app.get("/api/admin/users", tags=["admin"])
def admin_users(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    return [user_out(u) for u in db.scalars(select(User).order_by(User.id)).all()]


@app.put("/api/admin/users/{uid}/role", tags=["admin"])
def admin_role(uid: int, body: RoleIn, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    u = db.get(User, uid)
    if not u:
        raise HTTPException(404, "User not found")
    if u.role == "admin" and body.role != "admin" and db.scalar(select(func.count(User.id)).where(User.role == "admin")) <= 1:
        raise HTTPException(400, "Cannot demote the last administrator")
    u.role = body.role
    audit(db, admin.id, "role_change", u.email, body.role)
    db.commit()
    return user_out(u)


@app.post("/api/admin/users/{uid}/reset-password", tags=["admin"])
def admin_reset(uid: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    import secrets
    u = db.get(User, uid)
    if not u:
        raise HTTPException(404, "User not found")
    temp = secrets.token_urlsafe(10)
    u.password_hash = hash_password(temp)
    audit(db, admin.id, "password_reset", u.email)
    db.commit()
    return {"temporary_password": temp, "note": "Shown once. Ask the user to change it after signing in."}


@app.get("/api/admin/audit", tags=["admin"])
def admin_audit(offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
                admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    rows = db.scalars(page(select(AuditLog).order_by(AuditLog.id.desc()), offset, limit)).all()
    return [{"ts": a.ts.isoformat(), "user_id": a.user_id, "action": a.action, "target": a.target, "detail": a.detail} for a in rows]


@app.get("/api/admin/rejected", tags=["admin"])
def admin_rejected(offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
                   admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    rows = db.scalars(page(select(RejectedMessage).order_by(RejectedMessage.id.desc()), offset, limit)).all()
    return [{"ts": r.received_at.isoformat(), "device_id": r.device_id, "topic": r.topic, "reason": r.reason, "raw": r.raw} for r in rows]


# ------------------------------------------------------------------ websocket
@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket, token: str = ""):
    try:
        data = decode_token(token)
    except jwt.PyJWTError:
        await ws.close(code=4401)
        return
    with SessionLocal() as db:
        user = db.get(User, int(data["sub"]))
    if not user:
        await ws.close(code=4401)
        return
    await hub.connect(ws, user)
    try:
        await ws.send_json({"type": "hello", "user_id": user.id})
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        hub.disconnect(ws)


FRONTEND = Path(os.environ.get("FRONTEND_DIR", Path(__file__).resolve().parents[2] / "frontend"))
if FRONTEND.is_dir():
    app.mount("/", StaticFiles(directory=FRONTEND, html=True), name="frontend")
