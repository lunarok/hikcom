"""Hikvision video intercom to MQTT bridge.

Connects to the intercom with the official Hikvision SDK (HCNetSDK), listens to
its alarm channel and publishes what happens to MQTT, with Home Assistant MQTT
discovery.

Two kinds of messages:

- ``<topic>/event``: one message per event (unlock, refused card, ring, call
  dismissed, tamper, door not closed, motion). These are **not retained**: an
  event happens once and must never be replayed when Home Assistant or the
  broker restarts. Home Assistant sees them through an ``event`` entity, which
  fires again even when the same code is used twice in a row.
- ``<topic>/status``: the legacy state message (motion, ring...), also not
  retained any more. The ``card`` field is always empty: use the event entity
  to know who unlocked. Motion and ring go back to off by themselves
  (``off_delay``).

``<topic>/availability`` says ``online`` or ``offline`` (last will), so Home
Assistant shows the entities unavailable when the bridge is down.
"""

from __future__ import annotations

import json
import logging
import signal
import sys
import threading
import time
from ctypes import POINTER, byref, cast, sizeof
from datetime import datetime, timezone

import paho.mqtt.client as mqtt

import config
from hcnetsdk import (
    ALARMINFO_V30_ALARMTYPE_MOTION_DETECTION,
    COMM_ALARM_V30,
    COMM_ALARM_VIDEO_INTERCOM,
    COMM_UPLOAD_VIDEO_INTERCOM_EVENT,
    HCNetSDK,
    NET_DVR_ALARMINFO_V30,
    NET_DVR_DEVICEINFO_V30,
    NET_DVR_SETUPALARM_PARAM,
    NET_DVR_VIDEO_INTERCOM_ALARM,
    NET_DVR_VIDEO_INTERCOM_EVENT,
    VIDEO_INTERCOM_ALARM_ALARMTYPE_DISMISS_INCOMING_CALL,
    VIDEO_INTERCOM_ALARM_ALARMTYPE_DOOR_NOT_CLOSED,
    VIDEO_INTERCOM_ALARM_ALARMTYPE_DOORBELL_RINGING,
    VIDEO_INTERCOM_ALARM_ALARMTYPE_TAMPERING_ALARM,
    VIDEO_INTERCOM_EVENT_EVENTTYPE_ILLEGAL_CARD_SWIPING_EVENT,
    VIDEO_INTERCOM_EVENT_EVENTTYPE_UNLOCK_LOG,
    fMessageCallBack,
)

logging.basicConfig(
    level=config.log_level,
    format="%(asctime)s %(levelname)s %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("hikcom")

TOPIC_EVENT = f"{config.mqtt_topic}/event"
TOPIC_STATUS = f"{config.mqtt_topic}/status"
TOPIC_AVAILABILITY = f"{config.mqtt_topic}/availability"

EVENT_TYPES = [
    "unlock",
    "illegal_card",
    "ring",
    "dismiss",
    "tamper",
    "door_not_closed",
    "motion",
]

# Legacy status message: every field false and no card.
IDLE_STATUS = {
    "motion": False,
    "card": "",
    "ring": False,
    "dismiss": False,
    "tamper": False,
    "notclosed": False,
}
# Legacy status field set to true for each event type.
STATUS_FIELD = {
    "ring": "ring",
    "dismiss": "dismiss",
    "tamper": "tamper",
    "door_not_closed": "notclosed",
    "motion": "motion",
}

DEVICE = {
    "identifiers": [f"hikcom_{config.mqtt_topic}"],
    "name": config.device_name,
    "manufacturer": "Hikvision",
    "model": "Video intercom (hikcom)",
}

client = mqtt.Client(
    mqtt.CallbackAPIVersion.VERSION2, client_id=f"hikcom-{config.mqtt_topic}"
)
stop = threading.Event()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def publish_event(event_type: str, **extra) -> None:
    """Publish one event, not retained, and the legacy status."""
    payload = {"event_type": event_type, "time": now_iso(), **extra}
    # card and source may be a code typed on the keypad: never logged.
    log.info(
        "Event %s %s",
        event_type,
        {k: v for k, v in extra.items() if k not in ("card", "source")},
    )
    client.publish(TOPIC_EVENT, json.dumps(payload), qos=1, retain=False)
    if field := STATUS_FIELD.get(event_type):
        status = {**IDLE_STATUS, field: True}
        client.publish(TOPIC_STATUS, json.dumps(status), qos=1, retain=False)


def decode_source(raw: bytes) -> str:
    """Readable source of an unlock: the code, "public", a device number..."""
    return raw.split(b"\x00", 1)[0].decode("ascii", errors="replace")


def callback(command, alarmer_pointer, alarminfo_pointer, buffer_length, user_pointer):
    """Alarm callback of the SDK (runs in an SDK thread)."""
    try:
        if command == COMM_ALARM_V30:
            info = cast(alarminfo_pointer, POINTER(NET_DVR_ALARMINFO_V30)).contents
            if info.dwAlarmType == ALARMINFO_V30_ALARMTYPE_MOTION_DETECTION:
                publish_event("motion")
            else:
                log.debug("COMM_ALARM_V30, unhandled dwAlarmType %s", info.dwAlarmType)
        elif command == COMM_ALARM_VIDEO_INTERCOM:
            info = cast(alarminfo_pointer, POINTER(NET_DVR_VIDEO_INTERCOM_ALARM)).contents
            alarm_type = {
                VIDEO_INTERCOM_ALARM_ALARMTYPE_DOORBELL_RINGING: "ring",
                VIDEO_INTERCOM_ALARM_ALARMTYPE_DISMISS_INCOMING_CALL: "dismiss",
                VIDEO_INTERCOM_ALARM_ALARMTYPE_TAMPERING_ALARM: "tamper",
                VIDEO_INTERCOM_ALARM_ALARMTYPE_DOOR_NOT_CLOSED: "door_not_closed",
            }.get(info.byAlarmType)
            if alarm_type:
                publish_event(alarm_type)
            else:
                log.debug("COMM_ALARM_VIDEO_INTERCOM, unhandled byAlarmType %s", info.byAlarmType)
        elif command == COMM_UPLOAD_VIDEO_INTERCOM_EVENT:
            info = cast(alarminfo_pointer, POINTER(NET_DVR_VIDEO_INTERCOM_EVENT)).contents
            if info.byEventType == VIDEO_INTERCOM_EVENT_EVENTTYPE_UNLOCK_LOG:
                record = info.uEventInfo.struUnlockRecord
                raw = bytes(record.byControlSrc)
                # "card" keeps the historical format (hexadecimal of the 32
                # bytes, padded with 00) so existing automations keep working;
                # "source" is the same, readable. Neither is logged: it may be
                # a code.
                publish_event(
                    "unlock",
                    card=raw.hex(),
                    source=decode_source(raw),
                    unlock_type=int(record.byUnlockType),
                )
            elif info.byEventType == VIDEO_INTERCOM_EVENT_EVENTTYPE_ILLEGAL_CARD_SWIPING_EVENT:
                publish_event("illegal_card", card="illegal")
            else:
                log.debug("COMM_UPLOAD_VIDEO_INTERCOM_EVENT, unhandled byEventType %s", info.byEventType)
        else:
            log.debug("Unhandled command %s", command)
    except Exception:  # never let an exception escape into the SDK
        log.exception("Error while handling an intercom event")


def discovery() -> None:
    """Home Assistant MQTT discovery (retained, as discovery should be)."""
    availability = {
        "availability_topic": TOPIC_AVAILABILITY,
        "payload_available": "online",
        "payload_not_available": "offline",
    }
    configs = {
        "event/hikcom/event/config": {
            "name": "Event",
            "unique_id": "mqtt.hikcom.event",
            "default_entity_id": "event.hikcom_event",
            "state_topic": TOPIC_EVENT,
            "event_types": EVENT_TYPES,
            "icon": "mdi:doorbell-video",
        },
        "binary_sensor/hikcom/motion/config": {
            "name": "Motion",
            "unique_id": "mqtt.hikcom.motion",
            "device_class": "motion",
            "state_topic": TOPIC_STATUS,
            "value_template": "{{ value_json.motion }}",
            "payload_on": True,
            "payload_off": False,
            "off_delay": config.off_delay,
        },
        "binary_sensor/hikcom/ring/config": {
            "name": "Ring",
            "unique_id": "mqtt.hikcom.ring",
            "device_class": "sound",
            "state_topic": TOPIC_STATUS,
            "value_template": "{{ value_json.ring }}",
            "payload_on": True,
            "payload_off": False,
            "off_delay": config.off_delay,
        },
    }
    prefix = config.discovery_prefix
    for path, payload in configs.items():
        payload = {**payload, **availability, "device": DEVICE}
        client.publish(f"{prefix}/{path}", json.dumps(payload), qos=1, retain=True)
    # The "Code" sensor read the code from a retained state, which was replayed
    # at every restart: it is replaced by the event entity. An empty retained
    # config removes it from Home Assistant.
    if config.remove_legacy_code_sensor:
        client.publish(f"{prefix}/sensor/hikcom/card/config", "", qos=1, retain=True)


def on_connect(client, userdata, flags, reason_code, properties):
    if reason_code.is_failure:
        log.error("MQTT connection refused: %s", reason_code)
        return
    log.info("MQTT connected")
    discovery()
    # Replace any old retained status (it could hold the last unlock code) by
    # an idle one, then go online.
    client.publish(TOPIC_STATUS, json.dumps(IDLE_STATUS), qos=1, retain=True)
    client.publish(TOPIC_AVAILABILITY, "online", qos=1, retain=True)


def on_disconnect(client, userdata, flags, reason_code, properties):
    if not stop.is_set():
        log.warning("MQTT disconnected (%s), reconnecting", reason_code)


def connect_mqtt() -> None:
    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.will_set(TOPIC_AVAILABILITY, "offline", qos=1, retain=True)
    client.reconnect_delay_set(min_delay=1, max_delay=60)
    if config.mqtt_user:
        client.username_pw_set(config.mqtt_user, config.mqtt_pass)
    while not stop.is_set():
        try:
            client.connect(config.mqtt_host, config.mqtt_port, keepalive=60)
            break
        except OSError as err:
            log.warning("MQTT broker unreachable (%s), retrying in 10 s", err)
            stop.wait(10)
    client.loop_start()


def connect_intercom() -> tuple[int, int]:
    """Log in to the intercom and open its alarm channel (retries forever)."""
    HCNetSDK.NET_DVR_Init()
    HCNetSDK.NET_DVR_SetValidIP(0, True)
    # The SDK reconnects by itself after a network loss and re-opens the
    # alarm channel: check every 10 s.
    HCNetSDK.NET_DVR_SetConnectTime(5000, 3)
    HCNetSDK.NET_DVR_SetReconnect(10000, True)
    HCNetSDK.NET_DVR_SetDVRMessageCallBack_V50(0, message_callback, None)

    while not stop.is_set():
        log.info("Connecting to the intercom at %s", config.intercom_host)
        device_info = NET_DVR_DEVICEINFO_V30()
        user_id = HCNetSDK.NET_DVR_Login_V30(
            config.intercom_host.encode("utf-8"),
            config.intercom_port,
            config.intercom_user.encode("utf-8"),
            config.intercom_pass.encode("utf-8"),
            byref(device_info),
        )
        if user_id < 0:
            log.error("Login failed, SDK error %s; retrying in 30 s", HCNetSDK.NET_DVR_GetLastError())
            stop.wait(30)
            continue

        alarm_param = NET_DVR_SETUPALARM_PARAM()
        alarm_param.dwSize = sizeof(NET_DVR_SETUPALARM_PARAM)
        alarm_param.byLevel = 1
        alarm_param.byAlarmInfoType = 1
        alarm_param.byFaceAlarmDetection = 1
        alarm_handle = HCNetSDK.NET_DVR_SetupAlarmChan_V41(user_id, byref(alarm_param))
        if alarm_handle < 0:
            log.error(
                "Opening the alarm channel failed, SDK error %s; retrying in 30 s",
                HCNetSDK.NET_DVR_GetLastError(),
            )
            HCNetSDK.NET_DVR_Logout_V30(user_id)
            stop.wait(30)
            continue

        log.info("Connected to the intercom, listening to its events")
        return user_id, alarm_handle
    return -1, -1


# Keep a reference: the SDK calls it from its own threads.
message_callback = fMessageCallBack(callback)


def shutdown(*_args) -> None:
    stop.set()


def main() -> None:
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    connect_mqtt()
    user_id, alarm_handle = connect_intercom()

    while not stop.is_set():
        stop.wait(1)

    log.info("Stopping")
    if alarm_handle >= 0:
        HCNetSDK.NET_DVR_CloseAlarmChan_V30(alarm_handle)
    if user_id >= 0:
        HCNetSDK.NET_DVR_Logout_V30(user_id)
    HCNetSDK.NET_DVR_Cleanup()
    client.publish(TOPIC_AVAILABILITY, "offline", qos=1, retain=True).wait_for_publish(5)
    client.loop_stop()
    client.disconnect()


if __name__ == "__main__":
    main()
