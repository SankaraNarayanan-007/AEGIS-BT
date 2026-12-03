"""Deterministic battery analytics. Pure functions: no DB, no network.

Every output says how it was obtained (MEASURED / CALCULATED / ESTIMATED /
HEURISTIC) so the UI can keep measured values and model outputs apart.
"""
from datetime import datetime, timedelta
from statistics import median

from .chemistry import GENERIC_PARAMS

CURRENT_DEADBAND_A = 0.1

# JBD / Xiaoxiang protection bitmask (bytes 20-21 of the 0x03 response)
JBD_PROTECTION_BITS = {
    0: "CELL_OVERVOLTAGE", 1: "CELL_UNDERVOLTAGE", 2: "PACK_OVERVOLTAGE", 3: "PACK_UNDERVOLTAGE",
    4: "CHARGE_OVERTEMP", 5: "CHARGE_UNDERTEMP", 6: "DISCHARGE_OVERTEMP", 7: "DISCHARGE_UNDERTEMP",
    8: "CHARGE_OVERCURRENT", 9: "DISCHARGE_OVERCURRENT", 10: "SHORT_CIRCUIT", 11: "FRONT_END_IC_ERROR",
    12: "SOFTWARE_LOCK",
}


def decode_protection(raw: int | None) -> list[str]:
    if not raw:
        return []
    return [name for bit, name in JBD_PROTECTION_BITS.items() if raw & (1 << bit)]


def operating_state(current: float | None) -> str:
    if current is None:
        return "unknown"
    if current > CURRENT_DEADBAND_A:
        return "charging"
    if current < -CURRENT_DEADBAND_A:
        return "discharging"
    return "idle"


def device_data_state(last_seen: datetime | None, now: datetime, stale_s: int, offline_s: int) -> str:
    if last_seen is None:
        return "OFFLINE"
    age = (now - last_seen).total_seconds()
    if age <= stale_s:
        return "LIVE"
    if age <= offline_s:
        return "STALE"
    return "OFFLINE"


def c_rates(current: float | None, nominal_ah: float | None) -> dict:
    """C-rate = current / nominal capacity, with charge and discharge kept separate."""
    if current is None or not nominal_ah or nominal_ah <= 0:
        return {"charge_c": None, "discharge_c": None, "basis": "CALCULATED"}
    return {"charge_c": round(max(current, 0) / nominal_ah, 4),
            "discharge_c": round(max(-current, 0) / nominal_ah, 4), "basis": "CALCULATED"}


def finding(code, severity, message, basis="rule"):
    return {"code": code, "severity": severity, "message": message, "basis": basis}


def evaluate_safety(profile: dict | None, *, series_cells: int | None, nominal_ah: float | None,
                    reading: dict, chemistry_known: bool) -> list[dict]:
    """Deterministic safety rules. Thresholds come ONLY from the chemistry profile.

    reading keys: voltage, current, soc, temperature, chg_mos, dis_mos, protection_raw,
    status, fw, cell_voltages (list|None), cells (BMS-reported series count|None).
    Nothing here can be overridden by recommendations.
    """
    P = profile or GENERIC_PARAMS
    out = []
    cur = reading.get("current")
    state = operating_state(cur)
    v = reading.get("voltage")

    # --- BMS hardware protection flags (authoritative) ---
    flags = decode_protection(reading.get("protection_raw"))
    for f in flags:
        out.append(finding("BMS_" + f, "critical", f"BMS protection active: {f.replace('_', ' ').title()}", "bms"))
    status = reading.get("status") or ""
    if reading.get("protection_raw") is None and status.startswith("PROTECTION"):
        # Legacy firmware derived this string from the balance bitmask (known bug).
        out.append(finding("LEGACY_PROTECTION_UNVERIFIED", "warning",
                           "Legacy firmware reported a protection status that cannot be trusted "
                           "(it misreads the balance bitmask). Flash firmware v2 to get verified "
                           "protection flags.", "bms"))

    # --- per-cell voltage ---
    cells = series_cells or reading.get("cells")
    bms_cells = reading.get("cells")
    if series_cells and bms_cells and series_cells != bms_cells:
        out.append(finding("CELL_COUNT_MISMATCH", "warning",
                           f"Configured series cells ({series_cells}) differ from BMS-reported ({bms_cells}). "
                           "Check the battery configuration.", "config"))
    cv = reading.get("cell_voltages")
    lo, hi = P.get("v_cell_min"), P.get("v_cell_max")
    if lo is None or hi is None:
        out.append(finding("VOLTAGE_UNCHECKED", "info",
                           "No chemistry selected: per-cell voltage limits are unknown, so voltage is not "
                           "range-checked (BMS protection flags still apply).", "config"))
    elif cv:
        basis = "measured per-cell"
        vmin, vmax = min(cv), max(cv)
        out += _voltage_findings(vmin, vmax, lo, hi, P["v_warn_margin"], basis)
    elif cells and v is not None:
        avg = v / cells
        out += _voltage_findings(avg, avg, lo, hi, P["v_warn_margin"], f"pack average over {cells} cells")
    else:
        out.append(finding("VOLTAGE_UNCHECKED", "info",
                           "Series cell count unknown: set it in the battery configuration to enable "
                           "per-cell voltage checks.", "config"))

    # --- temperature ---
    t = reading.get("temperature")
    if t is not None:
        if state == "charging":
            tmin, tmax, where = P["temp_chg_min"], P["temp_chg_max"], "charging"
        else:
            tmin, tmax, where = P["temp_dis_min"], P["temp_dis_max"], "discharge/idle"
        m = P["temp_warn_margin"]
        if t > tmax:
            out.append(finding("OVERTEMPERATURE", "critical", f"{t:.1f} °C exceeds the {where} limit of {tmax:g} °C"))
        elif t > tmax - m:
            out.append(finding("HIGH_TEMPERATURE", "warning", f"{t:.1f} °C is within {m:g} °C of the {where} limit ({tmax:g} °C)"))
        if t < tmin:
            out.append(finding("UNDERTEMPERATURE", "critical", f"{t:.1f} °C is below the {where} limit of {tmin:g} °C"))
        elif t < tmin + m:
            out.append(finding("LOW_TEMPERATURE", "warning", f"{t:.1f} °C is within {m:g} °C of the {where} lower limit ({tmin:g} °C)"))

    # --- current / C-rate ---
    if cur is not None:
        if nominal_ah:
            cr = c_rates(cur, nominal_ah)
            if cr["charge_c"] > P["max_charge_c"] * 1.25:
                out.append(finding("CHARGE_CURRENT_EXCESSIVE", "critical", f"Charge rate {cr['charge_c']:.2f}C far above limit {P['max_charge_c']:g}C"))
            elif cr["charge_c"] > P["max_charge_c"]:
                out.append(finding("CHARGE_CURRENT_HIGH", "warning", f"Charge rate {cr['charge_c']:.2f}C above limit {P['max_charge_c']:g}C"))
            if cr["discharge_c"] > P["max_discharge_c"] * 1.25:
                out.append(finding("DISCHARGE_CURRENT_EXCESSIVE", "critical", f"Discharge rate {cr['discharge_c']:.2f}C far above limit {P['max_discharge_c']:g}C"))
            elif cr["discharge_c"] > P["max_discharge_c"]:
                out.append(finding("DISCHARGE_CURRENT_HIGH", "warning", f"Discharge rate {cr['discharge_c']:.2f}C above limit {P['max_discharge_c']:g}C"))
        else:
            out.append(finding("CRATE_UNCHECKED", "info", "Nominal capacity unknown: current/C-rate limits are not checked.", "config"))

    # --- SOC ---
    soc = reading.get("soc")
    if soc is not None:
        if soc <= P["soc_critical"]:
            out.append(finding("SOC_CRITICAL", "critical", f"State of charge {soc:.0f}% is critically low"))
        elif soc <= P["soc_low"]:
            out.append(finding("SOC_LOW", "warning", f"State of charge {soc:.0f}% is low"))
        elif soc >= P["soc_high_warn"]:
            out.append(finding("SOC_HIGH", "warning" if state == "charging" else "info", f"State of charge {soc:.0f}% is very high"))

    # --- MOSFET status ---
    if reading.get("chg_mos") is False and not flags:
        out.append(finding("CHG_MOS_OFF", "info" if (soc or 0) >= 95 else "warning", "Charge MOSFET is off", "bms"))
    if reading.get("dis_mos") is False and not flags:
        out.append(finding("DIS_MOS_OFF", "info" if (soc is not None and soc <= P["soc_low"]) else "warning", "Discharge MOSFET is off", "bms"))
    return out


def _voltage_findings(vmin, vmax, lo, hi, margin, basis):
    out = []
    if vmax > hi:
        out.append(finding("CELL_OVERVOLTAGE", "critical",
                           f"Cell voltage {vmax:.3f} V exceeds {hi:g} V ({basis}). If this looks wrong, "
                           "check the chemistry and series-cell count."))
    elif vmax > hi - margin:
        out.append(finding("CELL_VOLTAGE_HIGH", "warning", f"Cell voltage {vmax:.3f} V is near the {hi:g} V limit ({basis})"))
    if vmin < lo:
        out.append(finding("CELL_UNDERVOLTAGE", "critical",
                           f"Cell voltage {vmin:.3f} V below {lo:g} V ({basis}). If this looks wrong, "
                           "check the chemistry and series-cell count."))
    elif vmin < lo + margin:
        out.append(finding("CELL_VOLTAGE_LOW", "warning", f"Cell voltage {vmin:.3f} V is near the {lo:g} V limit ({basis})"))
    return out


def overall_status(findings: list[dict]) -> str:
    sev = {f["severity"] for f in findings}
    return "critical" if "critical" in sev else "warning" if "warning" in sev else "ok"


# ---------------------------------------------------------------- capacity / SOH
def capacity_observations(rows, *, min_delta_soc=20.0, max_gap_s=20.0):
    """Coulomb-count monotonic charge/discharge segments to observe full capacity.

    rows: list of (ts: datetime, current_A, soc_pct), time-ordered, measured data only.
    capacity = integral(|I| dt) / (|delta SOC| / 100)
    Relative uncertainty ~ 1/|delta SOC| from integer SOC quantisation (±0.5 % at each end),
    ignoring current-sensor error. The result is relative to the BMS's own SOC scale.
    """
    obs = []
    seg = []

    def flush():
        if len(seg) >= 2:
            d_soc = seg[-1][2] - seg[0][2]
            direction = 1 if seg[0][1] > 0 else -1
            if d_soc * direction >= min_delta_soc:
                ah = 0.0
                for a, b in zip(seg, seg[1:]):
                    dt = (b[0] - a[0]).total_seconds()
                    ah += abs((a[1] + b[1]) / 2.0) * dt / 3600.0
                dd = abs(d_soc)
                obs.append({"start": seg[0][0], "end": seg[-1][0], "direction": "charge" if direction > 0 else "discharge",
                            "delta_soc": dd, "throughput_ah": round(ah, 3),
                            "capacity_ah": round(ah / (dd / 100.0), 3), "rel_uncertainty": round(1.0 / dd, 4)})
        seg.clear()

    for ts, cur, soc in rows:
        if cur is None or soc is None or abs(cur) <= CURRENT_DEADBAND_A:
            flush()
            continue
        if seg:
            same_dir = (cur > 0) == (seg[-1][1] > 0)
            gap = (ts - seg[-1][0]).total_seconds()
            if not same_dir or gap > max_gap_s or gap <= 0:
                flush()
        seg.append((ts, cur, soc))
    flush()
    return obs


def estimate_soh(observations, reference_ah, *, max_rel_unc=0.10):
    """Capacity-based SOH = estimated current capacity / reference capacity * 100."""
    good = [o for o in observations if o["rel_uncertainty"] <= max_rel_unc]
    if not reference_ah:
        return {"value": None, "label": "UNAVAILABLE", "method": None, "n_observations": len(good),
                "reason": "Nominal/reference capacity is not set for this battery."}
    if not good:
        return {"value": None, "label": "UNAVAILABLE", "method": None, "n_observations": 0,
                "reason": "No qualifying capacity observation yet. SOH needs a charge or discharge "
                          "spanning at least 20% SOC while telemetry is recorded."}
    cap = median(o["capacity_ah"] for o in good)
    n = len(good)
    return {"value": round(cap / reference_ah * 100.0, 1), "estimated_capacity_ah": round(cap, 2),
            "reference_capacity_ah": reference_ah, "label": "ESTIMATED",
            "method": "coulomb counting over charge/discharge segments",
            "confidence": "medium" if n >= 3 else "low", "n_observations": n,
            "limitations": "Relative to the BMS's own SOC scale; not a laboratory capacity test. "
                           "Not validated against a reference measurement."}


def estimate_rul(soh, cycles, profile, chemistry_confirmed):
    """Simple heuristic, clearly labelled. Not a validated degradation model."""
    P = profile or GENERIC_PARAMS
    eol, rated = P.get("eol_soh"), P.get("rated_cycles")
    base = {"label": "HEURISTIC", "validated": False}
    if not chemistry_confirmed or not rated:
        return {**base, "value_cycles": None,
                "reason": "RUL needs a confirmed chemistry profile (rated cycle life and end-of-life criterion)."}
    if soh and soh.get("value") is not None and cycles and cycles >= 50 and soh["value"] < 99.5:
        fade_per_cycle = (100 - soh["value"]) / cycles
        rem = max(0, (soh["value"] - eol) / fade_per_cycle)
        return {**base, "value_cycles": int(rem), "method": "linear extrapolation of observed fade vs cycle count",
                "reason": "Linear extrapolation from a single estimated SOH point; real fade is non-linear."}
    if cycles is not None:
        return {**base, "value_cycles": int(max(0, rated - cycles)), "method": "nameplate rated cycle life minus cycles used",
                "reason": "Based on the profile's rated cycle life only (no usable SOH trend yet)."}
    return {**base, "value_cycles": None, "reason": "Cycle count not reported."}


# ---------------------------------------------------------------- event segmentation
def segment_events(rows, *, nominal_ah=None, fast_charge_c=None, deep_discharge_soc=20.0,
                   min_duration_s=30.0, max_gap_s=60.0):
    """Split telemetry into charging / discharging / rest events.

    rows: list of (ts, current, soc, temperature). Thresholds are parameters.
    """
    events, cur_ev = [], None

    def close():
        nonlocal cur_ev
        if cur_ev:
            cur_ev["end"] = cur_ev["_last"]
            cur_ev["duration_s"] = (cur_ev["end"] - cur_ev["start"]).total_seconds()
            if cur_ev["duration_s"] >= min_duration_s:
                n = cur_ev.pop("_n")
                cur_ev["avg_current_a"] = round(cur_ev.pop("_sum") / n, 3)
                cur_ev.pop("_last")
                cur_ev["flags"] = []
                if nominal_ah and cur_ev["type"] == "charging" and fast_charge_c is not None \
                        and cur_ev["peak_current_a"] / nominal_ah >= fast_charge_c:
                    cur_ev["flags"].append("fast_charge")
                if cur_ev["type"] == "discharging" and cur_ev["soc_end"] is not None \
                        and cur_ev["soc_end"] <= deep_discharge_soc:
                    cur_ev["flags"].append("deep_discharge")
                if nominal_ah:
                    cur_ev["peak_c"] = round(cur_ev["peak_current_a"] / nominal_ah, 3)
                events.append(cur_ev)
        cur_ev = None

    for ts, cur, soc, temp in rows:
        if cur is None:
            close()
            continue
        st = operating_state(cur)
        st = {"idle": "rest"}.get(st, st)
        if cur_ev and (st != cur_ev["type"] or (ts - cur_ev["_last"]).total_seconds() > max_gap_s):
            close()
        if not cur_ev:
            cur_ev = {"type": st, "start": ts, "_last": ts, "_n": 0, "_sum": 0.0, "soc_start": soc, "soc_end": soc,
                      "peak_current_a": 0.0, "max_temp_c": temp}
        cur_ev["_last"] = ts
        cur_ev["_n"] += 1
        cur_ev["_sum"] += cur
        cur_ev["soc_end"] = soc if soc is not None else cur_ev["soc_end"]
        cur_ev["peak_current_a"] = max(cur_ev["peak_current_a"], abs(cur))
        if temp is not None:
            cur_ev["max_temp_c"] = temp if cur_ev["max_temp_c"] is None else max(cur_ev["max_temp_c"], temp)
    close()
    return events


# ---------------------------------------------------------------- charging advice
def charging_advice(profile, confirmed, nominal_ah, reading, findings):
    """Deterministic advice. Never overrides safety findings; disabled unless the
    chemistry has been confirmed by the user."""
    if not profile or not confirmed:
        return {"enabled": False, "items": [],
                "reason": "Chemistry-specific advice is disabled until a chemistry is selected AND confirmed "
                          "for this battery. Safety monitoring remains active."}
    P = profile
    items = []
    sev = {f["severity"] for f in findings}
    t, soc = reading.get("temperature"), reading.get("soc")
    if "critical" in sev:
        verdict = "do_not_charge"
        items.append("Critical fault active: do not start or continue charging until it is cleared.")
    else:
        verdict = "ok"
        if t is not None and not (P["temp_chg_min"] + P["temp_warn_margin"] <= t <= P["temp_chg_max"] - P["temp_warn_margin"]):
            verdict = "wait"
            items.append(f"Temperature {t:.1f} °C is near/outside the charging window "
                         f"{P['temp_chg_min']:g}–{P['temp_chg_max']:g} °C: wait until it is inside.")
        if "warning" in sev:
            verdict = "wait" if verdict == "ok" else verdict
            items.append("A warning is active: resolve it before fast charging.")
    items.append(f"Charge current limit: {P['max_charge_c']:g}C"
                 + (f" (≈ {P['max_charge_c'] * nominal_ah:.1f} A)" if nominal_ah else " (set nominal capacity to see amps)") + ".")
    items.append(f"For daily use keep SOC between {P['daily_soc_min']:g}% and {P['daily_soc_max']:g}%.")
    if soc is not None and soc >= P["daily_soc_max"]:
        items.append("Already at or above the daily SOC ceiling; charge further only when range is needed.")
    items.append(f"Charge protocol for this chemistry: {P.get('charge_protocol') or 'n/a'}.")
    return {"enabled": True, "verdict": verdict, "items": items,
            "basis": "HEURISTIC rules from the chemistry profile; not a validated optimisation."}
