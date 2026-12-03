# Verification status (know what you are trusting)

## Verified by running it
* **Backend automated tests: 66 passed** (`pytest`).
  * All seven built-in profiles validate; invalid and custom profiles are handled.
  * The *same pack voltage* is judged correctly for 13S NMC, 16S LFP and 14S LFP; lead-acid and LTO limits work; unknown chemistry falls back to generic monitoring; measured per-cell voltages take priority.
  * Charging vs idle temperature windows, C-rate split, BMS protection flags, legacy-firmware status not trusted, advice disabled until confirmed and never overriding critical faults.
* **SOH accuracy check:** synthetic discharges with a *known* true capacity (50, 45, 38.5 Ah) are recovered within the stated SOC-quantisation uncertainty, also end-to-end through the database and API (true 90 % → estimated 86–94 %).
* **Ingest:** legacy payload mapping (`capacityAh` = residual), aliases, NaN / out-of-range / malformed rejection, implausible device clocks, duplicate sequence numbers, rejected-message log, simulated-data exclusion.
* **Access control:** users cannot read or modify each other's batteries, devices or alerts; admin-only chemistry/admin routes; device-token ingest; rate limiting; WebSocket delivery limited to owner/admin.
* **Live uvicorn run:** three simulated packs (13S NMC ≈52 V, 16S LFP ≈54 V, 6S lead-acid ≈12.7 V) judged correctly; LIVE → STALE transition observed with the last value retained.
* **Real MQTT broker run** (pure-Python `amqtt` broker): backend subscription, new device topic, legacy topic, malformed and unregistered messages recorded, last-will → OFFLINE.
* **Dashboard UI in a real browser (headless Chromium):** landing, login, overview, live battery (two chemistries, with and without per-cell data), history and batteries pages were rendered and visually checked at 1366 px, plus the live page at 390 px (mobile). No console or page errors. The animated gauge, energy-flow line, limit bars and number tweening were seen working on live simulated data.
* **Dashboard JavaScript** also executed in jsdom: all 10 views render real data with no runtime errors; WebSocket connects.
* **Firmware parser** (`jbd_parser.h`) host-compiled tests: values, checksum (every single-byte corruption rejected), fragmentation, no-NTC case, and a regression test for the original balance-bitmask bug.

## NOT verified: do these before relying on it
* The `.ino` sketch was only **syntax-checked against stub headers**, not built with the real ESP32 core or run on hardware. Flash it on a bench pack first.
* Only the pages listed above were checked visually; Health, Events, Alerts, Devices, Chemistry and Admin pages were exercised in jsdom but not inspected on screen. Only Chromium was used (not Safari/Firefox), and the mobile check covered the live page only.
* Mosquitto, TLS, PostgreSQL and the Docker Compose stack were not executed here.
* SOH and RUL are **not validated against laboratory capacity tests**. Chemistry parameters are generic, not cell-specific.
* No load/performance testing; the rate limiter is per-process memory.

## Deliberately not included
* AEGIS-BT mathematics (the disclosure was not provided), anomaly detection / ML, digital twin, reinforcement-learning charging, and the old keyword chat assistant.
* Spring Boot, React/TypeScript, TimescaleDB and Alembic migrations. The backend is **Python (FastAPI + SQLAlchemy)** because Java dependencies could not be fetched or tested in the build sandbox. Tables are created at start-up (`create_all`); add Alembic before evolving a production schema.
* E-mail password reset (needs SMTP): administrators issue temporary passwords instead.
* The old placeholder helpline number and the invented "fleet size" rows were dropped; fleet data now comes only from real registered batteries.
