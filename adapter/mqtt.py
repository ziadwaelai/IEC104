"""
MQTT side of the adapter.

  publish:   iec104/{device}/{ca}/{ioa}              value JSON (retained = last value)
             iec104/{device}/status                  connection status (retained)
             iec104/{device}/{ca}/{ioa}/cmd/result   command result
  subscribe: iec104/{device}/{ca}/{ioa}/cmd          command JSON: {"value": "OFF", "requestId": "abc"}
"""
import json
import logging
import uuid
from typing import Callable

import paho.mqtt.client as paho

log = logging.getLogger("mqtt")


class Mqtt:
    def __init__(self, cfg: dict, on_command: Callable[[str, int, int, dict], None]):
        self.base = cfg.get("base_topic", "iec104")
        self.on_command = on_command
        self.client = paho.Client(paho.CallbackAPIVersion.VERSION2, client_id=f"iec104-adapter-{uuid.uuid4().hex[:6]}")
        if cfg.get("username"):
            self.client.username_pw_set(cfg["username"], cfg.get("password"))
        self.client.will_set(f"{self.base}/adapter/status", "offline", qos=1, retain=True)
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message
        self.client.connect_async(cfg.get("host", "localhost"), int(cfg.get("port", 1883)))
        self.client.loop_start()          # paho reconnects by itself

    def publish_value(self, msg: dict) -> None:
        self._publish(f"{msg['device']}/{msg['ca']}/{msg['ioa']}", msg, retain=True)

    def publish_status(self, msg: dict) -> None:
        self._publish(f"{msg['device']}/status", msg, retain=True)

    def publish_result(self, msg: dict) -> None:
        self._publish(f"{msg['device']}/{msg['ca']}/{msg['ioa']}/cmd/result", msg, retain=False)

    def close(self) -> None:
        self.client.publish(f"{self.base}/adapter/status", "offline", qos=1, retain=True)
        self.client.loop_stop()
        self.client.disconnect()

    def _publish(self, topic: str, msg: dict, retain: bool) -> None:
        self.client.publish(f"{self.base}/{topic}", json.dumps(msg), qos=1, retain=retain)

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        log.info("MQTT connected (%s)", reason_code)
        client.publish(f"{self.base}/adapter/status", "online", qos=1, retain=True)
        client.subscribe(f"{self.base}/+/+/+/cmd", qos=1)

    def _on_message(self, client, userdata, msg):
        try:
            device, ca, ioa, _ = msg.topic[len(self.base) + 1:].split("/")
            payload = json.loads(msg.payload or b"{}")
            if not isinstance(payload, dict):
                payload = {"value": payload}
            self.on_command(device, int(ca), int(ioa), payload)
        except ValueError as e:
            log.warning("ignored bad command on %s: %s", msg.topic, e)
