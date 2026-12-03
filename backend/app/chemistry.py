"""Battery chemistry registry.

IMPORTANT: the built-in numbers are generic, conservative *typical* values for each
chemistry family. They are NOT validated for any specific cell. Always check them
against your cell's datasheet and edit/clone the profile (Admin -> Chemistry).
`validated` stays False until an administrator marks it otherwise.

Any EV battery can be supported without code changes: create a custom profile with
the cell's own limits, or leave the chemistry empty to use conservative generic
monitoring (per-cell voltage checks and chemistry-specific advice are then disabled).
"""
from copy import deepcopy

# Parameter keys, with (type, required)
PARAM_SPEC = {
    "v_cell_min": float,          # V per cell: undervoltage limit
    "v_cell_max": float,          # V per cell: overvoltage limit
    "v_cell_nominal": float,
    "v_warn_margin": float,       # V: warn this close to a voltage limit
    "temp_chg_min": float, "temp_chg_max": float,   # deg C allowed while charging
    "temp_dis_min": float, "temp_dis_max": float,   # deg C allowed while discharging/idle
    "temp_warn_margin": float,    # deg C: warn this close to a temperature limit
    "max_charge_c": float, "max_discharge_c": float, "fast_charge_c": float,
    "soc_low": float, "soc_critical": float, "soc_high_warn": float,
    "daily_soc_min": float, "daily_soc_max": float,
    "eol_soh": float,             # % capacity at end of life
    "rated_cycles": float,
    "charge_protocol": str,
}
OPTIONAL_PARAMS = {"charge_protocol"}


def _p(**kw):
    base = dict(v_warn_margin=0.05, temp_warn_margin=5.0, soc_low=20, soc_critical=8,
                soc_high_warn=98, eol_soh=80, charge_protocol="CC-CV")
    base.update(kw)
    return base


BUILTIN_PROFILES = {
    "nmc": dict(name="Li-ion NMC", params=_p(
        v_cell_min=3.0, v_cell_max=4.2, v_cell_nominal=3.65,
        temp_chg_min=0, temp_chg_max=45, temp_dis_min=-20, temp_dis_max=60,
        max_charge_c=1.0, max_discharge_c=2.0, fast_charge_c=0.7,
        daily_soc_min=20, daily_soc_max=80, rated_cycles=1000)),
    "nca": dict(name="Li-ion NCA", params=_p(
        v_cell_min=3.0, v_cell_max=4.2, v_cell_nominal=3.6,
        temp_chg_min=0, temp_chg_max=45, temp_dis_min=-20, temp_dis_max=60,
        max_charge_c=1.0, max_discharge_c=2.0, fast_charge_c=0.7,
        daily_soc_min=20, daily_soc_max=80, rated_cycles=800)),
    "lfp": dict(name="Li-ion LFP", params=_p(
        v_cell_min=2.5, v_cell_max=3.65, v_cell_nominal=3.2, v_warn_margin=0.04,
        temp_chg_min=0, temp_chg_max=45, temp_dis_min=-20, temp_dis_max=60,
        max_charge_c=1.0, max_discharge_c=3.0, fast_charge_c=1.0,
        daily_soc_min=10, daily_soc_max=100, rated_cycles=3000)),
    "lto": dict(name="Li-ion LTO", params=_p(
        v_cell_min=1.8, v_cell_max=2.8, v_cell_nominal=2.3,
        temp_chg_min=-30, temp_chg_max=55, temp_dis_min=-30, temp_dis_max=55,
        max_charge_c=3.0, max_discharge_c=5.0, fast_charge_c=3.0,
        daily_soc_min=5, daily_soc_max=100, rated_cycles=10000)),
    "lead_acid": dict(name="Lead-acid", params=_p(
        v_cell_min=1.75, v_cell_max=2.45, v_cell_nominal=2.0, v_warn_margin=0.05,
        temp_chg_min=0, temp_chg_max=40, temp_dis_min=-20, temp_dis_max=50,
        max_charge_c=0.3, max_discharge_c=1.0, fast_charge_c=0.3,
        soc_low=40, soc_critical=20, soc_high_warn=100,
        daily_soc_min=50, daily_soc_max=100, rated_cycles=500,
        charge_protocol="3-stage (bulk/absorption/float)")),
    "nimh": dict(name="NiMH", params=_p(
        v_cell_min=1.0, v_cell_max=1.65, v_cell_nominal=1.2,
        temp_chg_min=0, temp_chg_max=45, temp_dis_min=-20, temp_dis_max=55,
        max_charge_c=1.0, max_discharge_c=2.0, fast_charge_c=1.0,
        daily_soc_min=20, daily_soc_max=80, rated_cycles=500,
        charge_protocol="CC with -dV/dT termination")),
    "sodium_ion": dict(name="Sodium-ion", params=_p(
        v_cell_min=1.5, v_cell_max=4.0, v_cell_nominal=3.0, v_warn_margin=0.08,
        temp_chg_min=0, temp_chg_max=45, temp_dis_min=-20, temp_dis_max=60,
        max_charge_c=1.0, max_discharge_c=2.0, fast_charge_c=0.7,
        daily_soc_min=10, daily_soc_max=100, rated_cycles=2000)),
}
for _id, _v in BUILTIN_PROFILES.items():
    _v["notes"] = ("Generic typical values for this chemistry family, NOT validated for any "
                   "specific cell. Confirm against your cell datasheet before relying on them.")

# Used when a battery has no chemistry. Per-cell voltage checks are OFF (limits unknown).
GENERIC_PARAMS = _p(
    v_cell_min=None, v_cell_max=None, v_cell_nominal=None,
    temp_chg_min=0, temp_chg_max=45, temp_dis_min=-20, temp_dis_max=55,
    max_charge_c=1.0, max_discharge_c=2.0, fast_charge_c=None,
    daily_soc_min=None, daily_soc_max=None, rated_cycles=None)


class ProfileError(ValueError):
    pass


def validate_params(params: dict) -> dict:
    """Return a cleaned copy or raise ProfileError."""
    if not isinstance(params, dict):
        raise ProfileError("params must be an object")
    out = {}
    for key, typ in PARAM_SPEC.items():
        if key not in params or params[key] is None:
            if key in OPTIONAL_PARAMS:
                out[key] = ""
                continue
            raise ProfileError(f"missing parameter: {key}")
        v = params[key]
        if typ is str:
            out[key] = str(v)[:80]
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or abs(v) == float("inf"):
            raise ProfileError(f"{key} must be a finite number")
        out[key] = float(v)
    p = out
    if not 0 < p["v_cell_min"] < p["v_cell_nominal"] < p["v_cell_max"] <= 20:
        raise ProfileError("need 0 < v_cell_min < v_cell_nominal < v_cell_max <= 20")
    if p["v_warn_margin"] < 0 or p["v_warn_margin"] >= (p["v_cell_max"] - p["v_cell_min"]) / 2:
        raise ProfileError("v_warn_margin is negative or too large for the voltage window")
    if not p["temp_chg_min"] < p["temp_chg_max"] or not p["temp_dis_min"] < p["temp_dis_max"]:
        raise ProfileError("temperature minimum must be below maximum")
    if not -80 <= p["temp_dis_min"] and p["temp_dis_max"] <= 200:
        raise ProfileError("temperature limits outside plausible range")
    if p["temp_warn_margin"] < 0:
        raise ProfileError("temp_warn_margin must be >= 0")
    for k in ("max_charge_c", "max_discharge_c", "fast_charge_c"):
        if not 0 < p[k] <= 100:
            raise ProfileError(f"{k} must be in (0, 100]")
    if p["fast_charge_c"] > p["max_charge_c"]:
        raise ProfileError("fast_charge_c cannot exceed max_charge_c")
    if not 0 <= p["soc_critical"] < p["soc_low"] < p["soc_high_warn"] <= 100:
        raise ProfileError("need 0 <= soc_critical < soc_low < soc_high_warn <= 100")
    if not 0 <= p["daily_soc_min"] < p["daily_soc_max"] <= 100:
        raise ProfileError("need 0 <= daily_soc_min < daily_soc_max <= 100")
    if not 0 < p["eol_soh"] < 100:
        raise ProfileError("eol_soh must be in (0, 100)")
    if p["rated_cycles"] <= 0:
        raise ProfileError("rated_cycles must be > 0")
    return out


def seed_profiles(db):
    from .models import ChemistryProfile
    for pid, v in BUILTIN_PROFILES.items():
        if db.get(ChemistryProfile, pid) is None:
            db.add(ChemistryProfile(id=pid, name=v["name"], builtin=True, validated=False,
                                    notes=v["notes"], params=validate_params(deepcopy(v["params"]))))
    db.commit()
