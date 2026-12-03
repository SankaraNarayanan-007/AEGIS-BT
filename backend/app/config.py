"""Environment-based configuration. No secrets live in source code."""
import os
import secrets
import logging

log = logging.getLogger("voltguard")


def _b(v: str, default: bool) -> bool:
    if v is None or v == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


class Settings:
    def __init__(self):
        e = os.environ.get
        self.database_url = e("DATABASE_URL", "sqlite:///./voltguard.db")
        secret = e("JWT_SECRET", "")
        if not secret:
            secret = secrets.token_urlsafe(48)
            log.warning("JWT_SECRET not set: using a random per-process secret "
                        "(sessions will not survive a restart). Set JWT_SECRET in production.")
        self.jwt_secret = secret
        self.jwt_hours = int(e("JWT_EXPIRE_HOURS", "12"))
        self.allow_registration = _b(e("ALLOW_REGISTRATION"), True)
        self.cors_origins = [o.strip() for o in e("CORS_ORIGINS", "").split(",") if o.strip()]

        # MQTT (backend subscriber). Disabled when MQTT_HOST is empty.
        self.mqtt_host = e("MQTT_HOST", "")
        self.mqtt_port = int(e("MQTT_PORT", "1883"))
        self.mqtt_tls = _b(e("MQTT_TLS"), False)
        self.mqtt_ca_file = e("MQTT_CA_FILE", "")
        self.mqtt_username = e("MQTT_USERNAME", "")
        self.mqtt_password = e("MQTT_PASSWORD", "")
        # Topic namespace. Use a different prefix (e.g. voltguard-test) for tests.
        self.mqtt_prefix = e("MQTT_TOPIC_PREFIX", "voltguard").strip("/")
        # Old firmware publishes to one shared topic with no device id.
        self.legacy_topic = e("MQTT_LEGACY_TOPIC", "voltguard/telemetry/data")
        self.legacy_device_id = e("LEGACY_DEVICE_ID", "legacy-esp32")

        # Freshness classification
        self.stale_after_s = int(e("STALE_AFTER_S", "15"))
        self.offline_after_s = int(e("OFFLINE_AFTER_S", "60"))
        self.retention_days = int(e("TELEMETRY_RETENTION_DAYS", "180"))
        self.alert_dedupe_minutes = int(e("ALERT_DEDUPE_MINUTES", "10"))


settings = Settings()
