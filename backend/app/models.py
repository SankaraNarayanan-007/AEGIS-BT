from datetime import datetime, timezone
from sqlalchemy import (String, Integer, Float, Boolean, DateTime, ForeignKey, Text, JSON, Index)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from .db import Base


def utcnow():
    return datetime.now(timezone.utc)


class UTCDateTime(__import__("sqlalchemy").types.TypeDecorator):
    """Always store/return timezone-aware UTC (SQLite drops tzinfo otherwise)."""
    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20), default="user")  # admin | user
    account_type: Mapped[str] = mapped_column(String(20), default="single")  # single | fleet
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class ChemistryProfile(Base):
    __tablename__ = "chemistry_profiles"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    # True only when the parameters were checked against a real datasheet/experiment.
    validated: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str] = mapped_column(Text, default="")
    params: Mapped[dict] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Vehicle(Base):
    __tablename__ = "vehicles"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Battery(Base):
    __tablename__ = "batteries"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    battery_identifier: Mapped[str] = mapped_column(String(80), default="")
    # NULL chemistry => conservative generic monitoring, chemistry-specific advice disabled.
    chemistry_id: Mapped[str | None] = mapped_column(ForeignKey("chemistry_profiles.id"), nullable=True)
    chemistry_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    series_cells: Mapped[int | None] = mapped_column(Integer, nullable=True)
    parallel_cells: Mapped[int] = mapped_column(Integer, default=1)
    nominal_capacity_ah: Mapped[float | None] = mapped_column(Float, nullable=True)
    vehicle_id: Mapped[int | None] = mapped_column(ForeignKey("vehicles.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    chemistry = relationship("ChemistryProfile")


class Device(Base):
    __tablename__ = "devices"
    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    battery_id: Mapped[int | None] = mapped_column(ForeignKey("batteries.id"), nullable=True)
    protocol: Mapped[str] = mapped_column(String(30), default="generic")  # jbd-esp32 | generic
    token_hash: Mapped[str] = mapped_column(String(128))
    last_seen: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_state: Mapped[str] = mapped_column(String(12), default="OFFLINE")
    forced_offline: Mapped[bool] = mapped_column(Boolean, default=False)  # set by MQTT last-will
    fw_version: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Telemetry(Base):
    __tablename__ = "telemetry"
    id: Mapped[int] = mapped_column(primary_key=True)
    device_pk: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    battery_id: Mapped[int | None] = mapped_column(ForeignKey("batteries.id"), nullable=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime)            # time used for analytics
    received_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    time_source: Mapped[str] = mapped_column(String(10), default="server")  # device | server
    delayed: Mapped[bool] = mapped_column(Boolean, default=False)
    source: Mapped[str] = mapped_column(String(10), default="measured")     # measured | simulated
    seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    voltage: Mapped[float] = mapped_column(Float)
    current: Mapped[float | None] = mapped_column(Float, nullable=True)
    soc: Mapped[float | None] = mapped_column(Float, nullable=True)
    temperature: Mapped[float | None] = mapped_column(Float, nullable=True)
    residual_ah: Mapped[float | None] = mapped_column(Float, nullable=True)
    nominal_ah: Mapped[float | None] = mapped_column(Float, nullable=True)
    cycles: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chg_mos: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    dis_mos: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    balancing: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    protection_raw: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str | None] = mapped_column(String(300), nullable=True)
    extra: Mapped[dict] = mapped_column(JSON, default=dict)  # ntc, cell_voltages, cells, ambient...

    __table_args__ = (Index("ix_telemetry_battery_ts", "battery_id", "ts"),
                      Index("ix_telemetry_device_ts", "device_pk", "ts"))


class RejectedMessage(Base):
    """Anything we could not accept is kept here: nothing is silently discarded."""
    __tablename__ = "rejected_messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    received_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    device_id: Mapped[str] = mapped_column(String(80), default="")
    topic: Mapped[str] = mapped_column(String(200), default="")
    reason: Mapped[str] = mapped_column(String(300))
    raw: Mapped[str] = mapped_column(Text, default="")


class Alert(Base):
    __tablename__ = "alerts"
    id: Mapped[int] = mapped_column(primary_key=True)
    battery_id: Mapped[int] = mapped_column(ForeignKey("batteries.id"), index=True)
    code: Mapped[str] = mapped_column(String(60))
    severity: Mapped[str] = mapped_column(String(10))  # warning | critical
    message: Mapped[str] = mapped_column(String(400))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    acknowledged_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    action: Mapped[str] = mapped_column(String(60))
    target: Mapped[str] = mapped_column(String(120), default="")
    detail: Mapped[str] = mapped_column(Text, default="")
