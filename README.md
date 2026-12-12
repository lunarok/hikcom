# Hikvision intercom to MQTT bridge

Connects to a Hikvision video intercom with the official SDK and publishes its events to MQTT, with Home Assistant MQTT discovery.

Probably works with all Hikvision video intercoms, like:
 * DS-KD8003
 * DS-KV8113
 * DS-KV8213
 * DS-KV6113
 * DS-KV8413

Since it uses the official SDK it doesn't require custom firmware or other special things. The SDK in `lib/` is built for x86-64 Linux (glibc): the image runs on amd64 only.

**NOTE: hikvision actually queues the events, so the first time you will get a whole list of events, in a slow manner. just wait until its done**

## What is published

| Topic | Retained | Content |
|---|---|---|
| `<topic>/event` | **no** | One JSON message per event: `{"event_type": ..., "time": ...}` plus, for an unlock, `card` (hexadecimal of the source, padded with `00`), `source` (readable: the code typed, `public`, the number of an indoor station...) and `unlock_type`. Event types: `unlock`, `illegal_card`, `ring`, `dismiss`, `tamper`, `door_not_closed`, `motion`. |
| `<topic>/status` | no (an idle one is retained at start) | Legacy state message: `motion`, `ring`, `dismiss`, `tamper`, `notclosed` (`card` is always empty). |
| `<topic>/availability` | yes | `online`, or `offline` (last will) when the bridge stops. |

Events are **not retained** on purpose: an event happens once. A retained event is replayed by the broker every time Home Assistant or MQTT restarts, which, for an unlock, can open a door that nobody asked to open.

## Home Assistant

Discovery creates, under one device:

- **Event** (`event.hikcom_event`): fires at each event, even when the same code is used twice in a row. Its attributes hold `card`, `source` and `unlock_type` of an unlock.
- **Motion** and **Ring** (binary sensors): on at the event, back to off after `off_delay` seconds.

The former **Code** sensor (`unique_id` `mqtt.hikcom.card`) is removed: it read the code from a retained state, and its value was replayed at every restart. Set `remove_legacy_code_sensor=false` to keep it while you move your automations (it then stays empty).

Example, an automation on unlocks:

```yaml
triggers:
  - trigger: state
    entity_id: event.hikcom_event
    not_from: ["unknown", "unavailable"]
conditions:
  - condition: template
    value_template: "{{ trigger.to_state.attributes.event_type == 'unlock' }}"
actions:
  - action: logbook.log
    data:
      name: Intercom
      message: "unlocked by {{ trigger.to_state.attributes.source }}"
```

## Install

Edit `docker-compose.yml` (intercom, MQTT broker, topic), then:

```shell
docker compose up -d
```

Settings (environment variables):

| Variable | Default | |
|---|---|---|
| `intercom_host`, `intercom_user`, `intercom_pass` | required | Intercom address and account |
| `intercom_port` | 8000 | SDK port of the intercom |
| `mqtt_host` | required | MQTT broker |
| `mqtt_port`, `mqtt_user`, `mqtt_pass` | 1883, empty | |
| `mqtt_topic` | `intercom1` | Base topic |
| `discovery_prefix` | `homeassistant` | |
| `device_name` | `Intercom` | Name of the Home Assistant device |
| `off_delay` | 30 | Seconds before Motion and Ring go back to off |
| `remove_legacy_code_sensor` | `true` | Remove the former Code sensor |
| `log_level` | `INFO` | |

The bridge reconnects by itself to the broker and to the intercom. Passwords and unlock codes are never written to the log.

## Other info

TODO: add opening door via mqtt as well. (i dont need it myself yet)

Based off the excellent example from: https://github.com/laszlojakab/hikvision-intercom-python-demo
