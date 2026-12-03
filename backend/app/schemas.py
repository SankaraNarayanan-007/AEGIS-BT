import re
from pydantic import BaseModel, EmailStr, Field, field_validator

ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


class RegisterIn(BaseModel):
    email: EmailStr
    name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=8, max_length=128)
    account_type: str = Field(default="single", pattern="^(single|fleet)$")


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class PasswordChangeIn(BaseModel):
    current_password: str
    new_password: str = Field(min_length=8, max_length=128)


class BatteryIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    battery_identifier: str = Field(default="", max_length=80)
    chemistry_id: str | None = None
    chemistry_confirmed: bool = False
    series_cells: int | None = Field(default=None, ge=1, le=400)
    parallel_cells: int = Field(default=1, ge=1, le=1000)
    nominal_capacity_ah: float | None = Field(default=None, gt=0, le=20000)
    vehicle_id: int | None = None


class VehicleIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    notes: str = Field(default="", max_length=1000)


class DeviceIn(BaseModel):
    device_id: str
    name: str = Field(default="", max_length=120)
    protocol: str = Field(default="generic", pattern="^(generic|jbd-esp32)$")
    battery_id: int | None = None

    @field_validator("device_id")
    @classmethod
    def _dev(cls, v):
        if not ID_RE.match(v):
            raise ValueError("device_id must be 1-64 chars of letters, digits, _ . -")
        return v


class DeviceUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    battery_id: int | None = None
    unlink: bool = False


class ProfileIn(BaseModel):
    id: str = Field(pattern="^[a-z0-9_]{2,40}$")
    name: str = Field(min_length=1, max_length=120)
    validated: bool = False
    notes: str = Field(default="", max_length=2000)
    params: dict


class ProfileUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    validated: bool | None = None
    notes: str | None = Field(default=None, max_length=2000)
    params: dict | None = None


class RoleIn(BaseModel):
    role: str = Field(pattern="^(admin|user)$")
