"""Persistent MQTT subscriber (paho-mqtt). Auto-reconnects with backoff.

Topics: {prefix}/{device_id}/telemetry   JSON telemetry
        {prefix}/{device_id}/status      'online' | 'offline' (retained / last-will)
        MQTT_LEGACY_TOPIC                old firmware (no device id) -> LEGACY_DEVICE_ID
"""
import logging
import threading

import paho.mqtt.client as mqtt
from sqlalchemy import select

from .config import settings
from .db import SessionLocal
from .models import Device, utcnow
from .services import process_message, reject

log = logging.getLogger("voltguard.mqtt")


class MqttService:
    def __init__(self):
        self.client = None
        self.connected = False
        self.last_error = ""
        self.messages_received = 0
        self._lock = threading.Lock()

    @property
    def enabled(self):
        return bool(settings.mqtt_host)

    def start(self):
        if not self.enabled:
            log.info("MQTT disabled (MQTT_HOST empty). HTTP ingest remains available.")
            return
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="", clean_session=True)
        if settings.mqtt_username:
            c.username_pw_set(settings.mqtt_username, settings.mqtt_password)
        if settings.mqtt_tls:
            c.tls_set(ca_certs=settings.mqtt_ca_file or None)   # certificate verification ON
        c.reconnect_delay_set(min_delay=1, max_delay=30)
        c.on_connect, c.on_disconnect, c.on_message = self._on_connect, self._on_disconnect, self._on_message
        self.client = c
        c.connect_async(settings.mqtt_host, settings.mqtt_port, keepalive=30)
        c.loop_start()

    def stop(self):
        if self.client:
            self.client.loop_stop()
            self.client.disconnect()

    def _on_connect(self, client, userdata, flags, rc, props=None):
        if rc != 0:
            self.last_error = f"connect refused: {rc}"
            log.error("MQTT connect failed: %s", rc)
            return
        self.connected, self.last_error = True, ""
        client.subscribe([(f"{settings.mqtt_prefix}/+/telemetry", 1), (f"{settings.mqtt_prefix}/+/status", 1),
                          (settings.legacy_topic, 1)])
        log.info("MQTT connected, subscribed under '%s/'", settings.mqtt_prefix)

    def _on_disconnect(self, client, userdata, flags, rc, props=None):
        self.connected = False
        log.warning("MQTT disconnected (rc=%s); paho will retry automatically", rc)

    def _on_message(self, client, userdata, msg):
        self.messages_received += 1
        db = SessionLocal()
        try:
            handle_topic_message(db, msg.topic, msg.payload)
        except Exception:
            log.exception("unhandled error processing MQTT message")
        finally:
            db.close()


def handle_topic_message(db, topic: str, payload: bytes):
    """Route a message by topic. Separated from paho so it can be unit-tested."""
    if topic == settings.legacy_topic:
        return process_message(db, settings.legacy_device_id, payload, topic)
    parts = topic.split("/")
    prefix_len = len(settings.mqtt_prefix.split("/"))
    if len(parts) == prefix_len + 2 and "/".join(parts[:prefix_len]) == settings.mqtt_prefix:
        device_id, kind = parts[prefix_len], parts[prefix_len + 1]
        if kind == "telemetry":
            return process_message(db, device_id, payload, topic)
        if kind == "status":
            return _handle_status(db, device_id, payload)
    return reject(db, "", topic, "unexpected topic", payload)


def _handle_status(db, device_id, payload):
    """Broker last-will / birth message: 'offline' marks the device offline immediately."""
    from .services import check_devices
    dev = db.scalar(select(Device).where(Device.device_id == device_id))
    if not dev:
        return {"accepted": False, "reason": "unknown device"}
    text = payload.strip().lower()
    if text == b"offline":
        dev.forced_offline = True
        db.commit()
        check_devices(db)
    elif text == b"online":
        dev.forced_offline = False
        db.commit()
    return {"accepted": True}


mqtt_service = MqttService()
