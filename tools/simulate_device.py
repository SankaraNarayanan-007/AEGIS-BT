#!/usr/bin/env python3
"""Synthetic battery for testing WITHOUT hardware. Every message is flagged "simulated": true,
so the website labels it SIMULATED and keeps it out of health analytics and alerts.

  python tools/simulate_device.py --url http://localhost:8000 --device-id sim-lfp --token vg_... --preset lfp16
  python tools/simulate_device.py --mqtt-host localhost --mqtt-user sim-nmc --mqtt-pass ... --device-id sim-nmc --preset nmc13
Presets mimic different chemistries/pack sizes (voltage is a simple OCV model, not a real cell).
"""
import argparse, json, math, time, urllib.request

PRESETS = {  # (series cells, v_empty, v_full, capacity Ah)
    "nmc13": (13, 3.2, 4.15, 50.0), "lfp16": (16, 2.9, 3.45, 100.0), "lto20": (20, 1.9, 2.7, 30.0),
    "lead6": (6, 1.95, 2.15, 100.0), "nimh10": (10, 1.1, 1.4, 20.0), "na14": (14, 2.0, 3.9, 60.0),
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--preset", default="nmc13", choices=PRESETS)
    ap.add_argument("--device-id", required=True)
    ap.add_argument("--url"); ap.add_argument("--token")
    ap.add_argument("--mqtt-host"); ap.add_argument("--mqtt-port", type=int, default=1883)
    ap.add_argument("--mqtt-user"); ap.add_argument("--mqtt-pass"); ap.add_argument("--prefix", default="voltguard")
    ap.add_argument("--interval", type=float, default=2.0)
    ap.add_argument("--per-cell", action="store_true", help="also send individual cell voltages")
    ap.add_argument("--amps", type=float, default=10.0, help="discharge current; charges automatically at low SOC")
    ap.add_argument("--speedup", type=float, default=30.0, help="simulated seconds per real second")
    a = ap.parse_args()
    n, vlo, vhi, cap = PRESETS[a.preset]
    soc, seq, direction = 90.0, 0, -1
    client = None
    if a.mqtt_host:
        import paho.mqtt.client as mqtt
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        if a.mqtt_user: client.username_pw_set(a.mqtt_user, a.mqtt_pass)
        client.will_set(f"{a.prefix}/{a.device_id}/status", "offline", qos=1, retain=True)
        client.connect(a.mqtt_host, a.mqtt_port); client.loop_start()
        client.publish(f"{a.prefix}/{a.device_id}/status", "online", qos=1, retain=True)
    while True:
        if soc <= 25: direction = 1
        if soc >= 95: direction = -1
        cur = direction * a.amps
        soc = max(0.0, min(100.0, soc + 100 * cur * a.interval * a.speedup / 3600 / cap))
        cell_v = vlo + (vhi - vlo) * (0.15 + 0.85 * soc / 100) + 0.01 * cur / cap * 10
        seq += 1
        msg = {"voltage": round(cell_v * n, 2), "current": cur, "soc": round(soc), "temperature": round(25 + abs(cur) / cap * 8 + math.sin(seq / 20), 1),
               "cycles": 120, "capacityAh": round(cap * soc / 100, 2), "nominalCapacityAh": cap, "cells": n,
               "chgMos": True, "disMos": True, "balState": False, "protection": 0, "status": "NORMAL",
               "seq": seq, "ts": int(time.time()), "fw": "sim-1.0", "simulated": True}
        if a.per_cell:
            msg["cell_voltages"] = [round(cell_v + 0.004 * math.sin(seq / 7 + k) + (0.012 if k == 3 else 0), 3) for k in range(n)]
        body = json.dumps(msg).encode()
        if client:
            client.publish(f"{a.prefix}/{a.device_id}/telemetry", body, qos=0)
        else:
            req = urllib.request.Request(f"{a.url}/api/ingest/{a.device_id}", body, {"Content-Type": "application/json", "X-Device-Token": a.token})
            try: urllib.request.urlopen(req, timeout=5).read()
            except Exception as e: print("send failed:", e)
        print(f"{a.preset} seq={seq} V={msg['voltage']} I={cur} SOC={msg['soc']}")
        time.sleep(a.interval)


if __name__ == "__main__":
    main()
