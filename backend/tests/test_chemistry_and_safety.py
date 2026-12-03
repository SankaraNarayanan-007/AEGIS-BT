import pytest
from app.chemistry import BUILTIN_PROFILES, ProfileError, validate_params
from app import analytics as an


def prof(name):
    return validate_params(BUILTIN_PROFILES[name]["params"])


def codes(fs):
    return {f["code"] for f in fs}


def test_all_builtin_profiles_valid_and_cover_required_chemistries():
    assert set(BUILTIN_PROFILES) == {"nmc", "nca", "lfp", "lto", "lead_acid", "nimh", "sodium_ion"}
    for p in BUILTIN_PROFILES.values():
        validate_params(p["params"])


@pytest.mark.parametrize("patch", [{"v_cell_min": 4.5}, {"v_cell_max": 99}, {"temp_chg_min": 50},
                                   {"fast_charge_c": 9}, {"soc_critical": 50}, {"max_charge_c": -1},
                                   {"v_cell_nominal": float("nan")}])
def test_invalid_profiles_rejected(patch):
    p = dict(BUILTIN_PROFILES["nmc"]["params"], **patch)
    with pytest.raises(ProfileError):
        validate_params(p)


def test_missing_param_rejected():
    p = dict(BUILTIN_PROFILES["nmc"]["params"])
    del p["rated_cycles"]
    with pytest.raises(ProfileError):
        validate_params(p)


def base(v, **kw):
    r = dict(voltage=v, current=0.0, soc=50, temperature=25, chg_mos=True, dis_mos=True, protection_raw=0,
             status="NORMAL", cell_voltages=None, cells=None)
    r.update(kw)
    return r


def test_same_pack_voltage_judged_per_cell_by_chemistry():
    """52 V is fine for 13S NMC (4.0 V/cell) and 16S LFP (3.25 V/cell) but over-voltage for 14S LFP (3.71 V/cell)."""
    ok = lambda chem, n: an.evaluate_safety(prof(chem), series_cells=n, nominal_ah=50, reading=base(52.0), chemistry_known=True)
    assert "CELL_OVERVOLTAGE" not in codes(ok("nmc", 13))
    assert "CELL_OVERVOLTAGE" not in codes(ok("lfp", 16))
    assert "CELL_OVERVOLTAGE" in codes(ok("lfp", 14))


def test_lead_acid_12v_and_lto_limits():
    la = an.evaluate_safety(prof("lead_acid"), series_cells=6, nominal_ah=100, reading=base(12.6), chemistry_known=True)
    assert an.overall_status(la) == "ok"
    lto = an.evaluate_safety(prof("lto"), series_cells=20, nominal_ah=30, reading=base(20 * 2.9), chemistry_known=True)
    assert "CELL_OVERVOLTAGE" in codes(lto)


def test_measured_cell_voltages_take_priority():
    r = base(48.0, cell_voltages=[3.3, 3.3, 3.3, 3.3, 3.3, 3.3, 3.3, 3.3, 3.3, 3.3, 3.3, 3.3, 3.3, 3.3, 3.3, 2.4])
    fs = an.evaluate_safety(prof("lfp"), series_cells=16, nominal_ah=50, reading=r, chemistry_known=True)
    assert "CELL_UNDERVOLTAGE" in codes(fs)


def test_unknown_chemistry_is_conservative_generic():
    fs = an.evaluate_safety(None, series_cells=None, nominal_ah=None, reading=base(48.0, temperature=70), chemistry_known=False)
    c = codes(fs)
    assert "VOLTAGE_UNCHECKED" in c and "OVERTEMPERATURE" in c          # temperature still protected
    assert not any(x.startswith("CELL_") and x.endswith("VOLTAGE") for x in c)   # no invented voltage limits


def test_temperature_window_depends_on_charging_state():
    p = prof("nmc")
    cold_idle = an.evaluate_safety(p, series_cells=13, nominal_ah=50, reading=base(48, temperature=-5), chemistry_known=True)
    cold_chg = an.evaluate_safety(p, series_cells=13, nominal_ah=50, reading=base(48, temperature=-5, current=10), chemistry_known=True)
    assert "UNDERTEMPERATURE" not in codes(cold_idle) and "UNDERTEMPERATURE" in codes(cold_chg)


def test_c_rate_split_and_limits():
    assert an.c_rates(25, 50) == {"charge_c": 0.5, "discharge_c": 0.0, "basis": "CALCULATED"}
    assert an.c_rates(-100, 50)["discharge_c"] == 2.0
    assert an.c_rates(10, None)["charge_c"] is None
    fs = an.evaluate_safety(prof("nmc"), series_cells=13, nominal_ah=50, reading=base(48, current=-150), chemistry_known=True)
    assert "DISCHARGE_CURRENT_EXCESSIVE" in codes(fs)   # 3C vs 2C limit


def test_protection_flags_decoded_and_critical():
    assert an.decode_protection(0b0000_0100_0001) == ["CELL_OVERVOLTAGE", "SHORT_CIRCUIT"] or \
           set(an.decode_protection(0x0401)) == {"CELL_OVERVOLTAGE", "SHORT_CIRCUIT"}
    fs = an.evaluate_safety(prof("nmc"), series_cells=13, nominal_ah=50, reading=base(48, protection_raw=0x0001), chemistry_known=True)
    assert "BMS_CELL_OVERVOLTAGE" in codes(fs) and an.overall_status(fs) == "critical"


def test_legacy_protection_string_not_trusted():
    fs = an.evaluate_safety(prof("nmc"), series_cells=13, nominal_ah=50,
                            reading=base(48, protection_raw=None, status="PROTECTION:CELL_OV"), chemistry_known=True)
    assert "LEGACY_PROTECTION_UNVERIFIED" in codes(fs)
    assert an.overall_status(fs) == "warning"      # not escalated to a fake critical fault


def test_charging_advice_disabled_until_chemistry_confirmed_and_never_overrides_safety():
    p = prof("nmc")
    off = an.charging_advice(p, False, 50, base(48), [])
    assert off["enabled"] is False
    crit = an.charging_advice(p, True, 50, base(48), [{"severity": "critical"}])
    assert crit["verdict"] == "do_not_charge"
