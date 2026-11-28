"""paho helpers: MQTT 5 client factory and a publisher that can report broker acknowledgement."""
from __future__ import annotations

import logging
import os
import ssl
import time

import paho.mqtt.client as mqtt

from .config import Broker

log = logging.getLogger("mqtt")


def make_client(role: str, user: str, password: str) -> mqtt.Client:
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5,
                    client_id=f"shelly-thermostat-{role}-{os.getpid()}")
    c.username_pw_set(user, password)
    c.tls_set(cert_reqs=ssl.CERT_REQUIRED)
    c.reconnect_delay_set(1, 60)
    c.on_disconnect = lambda *a: log.warning("%s disconnected: %s", role, a[3] if len(a) > 3 else a)
    return c


def start(client: mqtt.Client, broker: Broker) -> None:
    client.connect_async(broker.host, broker.port, keepalive=60)
    client.loop_start()


def connect_failed(rc) -> bool:
    return bool(getattr(rc, "is_failure", rc != 0))


class Publisher:
    """Publish with QoS 1. wait=True blocks for the broker's PUBACK and surfaces rejections
    (e.g. ACL denied). Never use wait=True inside an MQTT callback: if the publishing client
    is also the subscribing client that would deadlock its network loop."""

    def __init__(self, client: mqtt.Client) -> None:
        self.client = client
        self.puback: dict[int, object] = {}
        client.on_publish = self._on_publish

    def _on_publish(self, _c, _ud, mid, reason_code=None, _props=None) -> None:
        self.puback[mid] = reason_code

    def publish(self, topic: str, payload: str, retain: bool = False, wait: bool = False) -> tuple[bool, str]:
        if not self.client.is_connected():
            log.error("publish %s failed: not connected to broker", topic)
            return False, "not connected to broker"
        info = self.client.publish(topic, payload, qos=1, retain=retain)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            log.error("publish %s failed rc=%s", topic, info.rc)
            return False, f"publish error {info.rc}"
        if not wait:
            return True, "queued"
        try:
            info.wait_for_publish(timeout=5)
        except (ValueError, RuntimeError) as e:
            return False, str(e)
        if not info.is_published():
            return False, "no acknowledgement from broker (timeout)"
        for _ in range(20):                       # the PUBACK reason code arrives via on_publish
            if info.mid in self.puback:
                break
            time.sleep(0.05)
        rc = self.puback.pop(info.mid, None)
        if rc is not None and getattr(rc, "is_failure", False):
            log.error("broker rejected %s: %s", topic, rc)
            return False, f"broker rejected publish: {rc} (check the writer's topic permissions)"
        return True, "acknowledged by broker"
