"""Settings, read from the environment (see docker-compose.yml)."""

import os


def _bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


intercom_host = os.environ["intercom_host"]
intercom_port = int(os.environ.get("intercom_port") or 8000)
intercom_user = os.environ["intercom_user"]
intercom_pass = os.environ["intercom_pass"]

mqtt_host = os.environ["mqtt_host"]
mqtt_port = int(os.environ.get("mqtt_port") or 1883)
mqtt_user = os.environ.get("mqtt_user", "")
mqtt_pass = os.environ.get("mqtt_pass", "")
mqtt_topic = os.environ.get("mqtt_topic") or "intercom1"

# Home Assistant MQTT discovery
discovery_prefix = os.environ.get("discovery_prefix") or "homeassistant"
device_name = os.environ.get("device_name") or "Intercom"
# Seconds after which the motion and ring binary sensors go back to off.
off_delay = int(os.environ.get("off_delay") or 30)
# Remove the legacy "Code" sensor (replaced by the event entity).
remove_legacy_code_sensor = _bool("remove_legacy_code_sensor", True)

log_level = (os.environ.get("log_level") or "INFO").upper()
