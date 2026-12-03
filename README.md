# VoltGuard AI — battery monitoring for **any** EV battery

A chemistry-agnostic rebuild of *Volt 3.0*. The browser no longer talks to a public MQTT broker and no longer
guesses health from a fixed 3.0–4.2 V cell range. A backend receives telemetry (MQTT or HTTPS), validates and
stores it, judges it against limits for **your** chemistry and pack size, and pushes it live to the website.

```
Battery+BMS → gateway (ESP32/BLE, CAN, UART…) → MQTT or HTTPS → backend (validate · store · analyse) → website (WebSocket)
```

## The interface
Dark "electric telemetry" theme with no external assets. The live page shows an animated state-of-charge gauge (turns amber/red when low), an energy-flow line
(moves toward the battery when charging, toward the load when discharging), animated numbers, and operating-window bars that place temperature and cell voltage
inside the limits of the battery's own chemistry profile, plus per-cell bars when the BMS reports them. A critical fault makes the hero panel pulse. Animations
respect the operating-system "reduce motion" setting. Styling lives in `frontend/theme.css`.

## What "any battery" means here
| You have | What to do |
|---|---|
| NMC, NCA, LFP, LTO, lead-acid, NiMH, sodium-ion | Pick it in **Batteries**; enter series cells (S) and nominal Ah. |
| Something else / exact datasheet limits | **Chemistry → Create custom profile** (admin). No code change needed. |
| Don't know the chemistry | Leave it blank → conservative generic monitoring (temperature, current, BMS flags). Per-cell voltage limits and chemistry advice stay **off** rather than guessed. |
| Any pack size / voltage | Voltage is judged **per cell** (`pack V ÷ series cells`, or real per-cell values if your BMS sends `cell_voltages`). C-rate = current ÷ nominal Ah. |
| Any BMS / gateway | Publish the JSON below over MQTT, or `POST /api/ingest/{device_id}`. The bundled ESP32+JBD firmware is one example. |

> **Built-in chemistry values are generic typical ranges, not validated for your cell.** Check your datasheet and clone/edit the profile.

## Quick start (no Docker)
```bash
cd backend
pip install -r requirements.txt
export JWT_SECRET="$(python -c 'import secrets;print(secrets.token_urlsafe(48))')"
uvicorn app.main:app --port 8000          # serves API + website → http://localhost:8000
```
1. **Sign up** (the first account becomes administrator).
2. **Batteries → Add**: chemistry, series cells, nominal Ah, tick "I confirm this chemistry".
3. **Devices → Register**: copy the one-time token, link the device to the battery.
4. Send data (below), or try the simulator:
   `python tools/simulate_device.py --url http://localhost:8000 --device-id <id> --token <tok> --preset lfp16`
   (simulated data is labelled **SIMULATED** and excluded from analytics and alerts). API docs: `/docs`.

Environment variables: `DATABASE_URL` (default SQLite file; use Postgres in production), `JWT_SECRET`, `MQTT_HOST/PORT/USERNAME/PASSWORD/TLS/CA_FILE`,
`MQTT_TOPIC_PREFIX`, `ALLOW_REGISTRATION`, `STALE_AFTER_S`, `OFFLINE_AFTER_S`, `TELEMETRY_RETENTION_DAYS`. With `MQTT_HOST` empty only HTTP ingest is active.

## Docker (Postgres + Mosquitto + backend)
```bash
cp .env.example .env                       # set the three secrets
docker run --rm -v "$PWD/mosquitto:/m" eclipse-mosquitto:2 sh -c \
 "touch /m/passwd && mosquitto_passwd -b /m/passwd voltguard-backend '<MQTT_BACKEND_PASSWORD>' && \
  mosquitto_passwd -b /m/passwd esp32-bms-01 '<device password>'"     # one broker user per device; username = device_id
docker compose up --build                  # http://localhost:8000
```
`mosquitto/acl` lets each device publish only `voltguard/<its own id>/…`. Beyond a LAN, add a TLS listener (8883) and set `MQTT_TLS=true`.

## Telemetry format (any BMS)
`voltage` is required; everything else is optional. **Units are already SI: V, A, Ah, °C, %.** The backend never applies BMS scale factors.

| Field (aliases) | Meaning |
|---|---|
| `voltage` (`pack_voltage`, `v`) | pack voltage, V |
| `current` (`pack_current`, `i`) | A, **positive = charging** |
| `soc`, `temperature`, `cycles` | % · °C (omit it if you have no sensor; nothing is invented) · count |
| `capacityAh` (`residual_capacity_ah`) | **residual** Ah (v1 firmware used this key for residual, not full, capacity) |
| `nominalCapacityAh` | nominal Ah (the value configured on the battery wins) |
| `cells`, `cell_voltages[]`, `ntc[]` | series count · per-cell volts (enables measured cell checks) · probe temperatures |
| `chgMos`, `disMos`, `balState` | booleans |
| `protection` | raw JBD protection bitmask (decoded as JBD) |
| `ts`, `seq`, `fw`, `simulated` | epoch seconds UTC (else server time is used and marked) · counter (duplicate detection) · firmware · test flag |

Topics: `voltguard/<device_id>/telemetry` and `voltguard/<device_id>/status` (`online`/`offline`, last-will).
Old v1 firmware on `voltguard/telemetry/data` is mapped to device `legacy-esp32` (register a device with that id).
Rejected messages are stored (Admin → Rejected), never silently dropped.

## What the numbers mean (labelled in the UI)
* **MEASURED** from the BMS · **CALCULATED** (power, C-rate, cell average) · **ESTIMATED** (SOH) · **HEURISTIC** (RUL, advice) · **SIMULATED**.
* **Data state:** LIVE (≤15 s) · STALE (≤60 s) · OFFLINE. Old values are kept but never shown as live.
* **Safety findings** are deterministic rules; thresholds come only from the chemistry profile. BMS protection flags are authoritative and advice can never override them.
* **SOH** = estimated capacity ÷ reference capacity, from coulomb counting over charge/discharge segments spanning ≥20 % SOC. It is relative to the BMS's own SOC scale and **not validated against a lab capacity test**. With no qualifying observation it shows *UNAVAILABLE*. (The old voltage/SOC "health score" was removed because it moved with charge level.)
* **RUL** is a heuristic (rated cycle life or linear fade) and stays disabled until the chemistry is confirmed.

## Firmware v2 (`firmware/`)
Fixes verified v1 bugs: protection read from the **balance** bytes (false faults whenever cells balanced), no checksum check, a fabricated
25 °C when no NTC exists, silently truncated JSON. Adds device ID, sequence, NTP timestamp, `cells`, `ntc[]`, raw `protection`, per-device
topics, broker credentials, optional TLS, last-will. Edit the CONFIG block (Wi-Fi, broker, `VG_DEVICE_ID`) and keep the three files together.
The parser is unit-tested on a PC: `cd firmware && g++ -std=c++17 -I ESP32_BMS_Bridge_v2 test_jbd_parser.cpp && ./a.out`.

## Tests
`cd backend && pytest -q` (66 tests). See `docs/VERIFICATION.md` for exactly what was and was not verified.

## Security notes
bcrypt passwords · JWT (12 h) · per-owner data isolation · device tokens stored hashed · login/ingest rate limits · audit log · secrets only via environment.
The session token lives in `sessionStorage` and the WebSocket passes it in the URL query: acceptable for a LAN/dev setup; use HTTPS and consider cookie auth for production.

# AEGIS-BT (VoltGuard AI)

### Adaptive Electrochemical Aging Fingerprint and Counterfactual Digital Twin for Battery Prognostics

[![Live Demo](https://img.shields.io/badge/Live%20Demo-Launch%20AEGIS--BT-00C853?style=for-the-badge)](https://aegis-bt.onrender.com/)

## 🌐 Live Deployment

**Access the application:** [AEGIS-BT (VoltGuard AI)](https://aegis-bt.onrender.com/)

> Hosted on Render with Neon PostgreSQL.
> The initial loading time may be longer due to free-tier server cold starts.