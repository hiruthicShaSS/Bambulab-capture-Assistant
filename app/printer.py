"""MQTT connection to the Bambu printer (LAN mode). Feeds reports to the tracker."""
import json
import logging
import ssl
import threading
import time

import paho.mqtt.client as mqtt

log = logging.getLogger("printer")


class Printer:
    def __init__(self, ip, serial, access_code, tracker, port=8883, ip_resolver=None):
        self.ip, self.serial, self.port = ip, serial, port
        self.ip_resolver = ip_resolver
        self.tracker = tracker
        self._disconnected = False
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        c.username_pw_set("bblp", access_code)
        c.tls_set(cert_reqs=ssl.CERT_NONE)
        c.tls_insecure_set(True)
        c.reconnect_delay_set(min_delay=2, max_delay=30)
        c.on_connect = self._on_connect
        c.on_disconnect = self._on_disconnect
        c.on_message = self._on_message
        self.client = c

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code != 0:
            log.error("MQTT connect failed: %s", reason_code)
            self.tracker.on_printer_connection(False, str(reason_code))
            return
        log.info("Connected to printer")
        self.tracker.on_printer_connection(True)
        client.subscribe(f"device/{self.serial}/report", qos=0)
        self.pushall()

    def pushall(self):
        self.client.publish(f"device/{self.serial}/request",
                            json.dumps({"pushing": {"sequence_id": "1", "command": "pushall"}}))

    def pause(self):
        self.client.publish(f"device/{self.serial}/request",
                            json.dumps({"print": {"sequence_id": "0", "command": "pause", "param": ""}}))

    def _on_disconnect(self, client, userdata, flags, reason_code, properties):
        self._disconnected = True
        log.warning("Printer disconnected (%s)", reason_code)
        self.tracker.on_printer_connection(False, str(reason_code))

    def _on_message(self, client, userdata, msg):
        try:
            data = json.loads(msg.payload.decode()).get("print")
            if data:
                self.tracker.on_report(data)
        except Exception:
            log.exception("Error processing MQTT message")

    def _resolve_ip(self, force=False):
        if self.ip_resolver is not None:
            resolved = self.ip_resolver.resolve(force=force)
            if resolved:
                self.ip = resolved
        return self.ip

    def run(self):
        first_attempt = True
        while True:
            try:
                ip = self._resolve_ip(force=not first_attempt)
                first_attempt = False
                if not ip:
                    self.tracker.on_printer_connection(False, "waiting for printer IP from Home Assistant")
                    log.warning("No printer IP available yet; retrying in 10s...")
                    time.sleep(10)
                    continue
                self._disconnected = False
                log.info("Connecting to printer %s...", ip)
                self.client.connect(ip, self.port, keepalive=60)
                while not self._disconnected:
                    rc = self.client.loop(timeout=1.0)
                    if rc != mqtt.MQTT_ERR_SUCCESS:
                        log.warning("Printer MQTT loop exited with rc=%s", rc)
                        self.tracker.on_printer_connection(False, f"MQTT rc={rc}")
                        break
                time.sleep(5)
            except Exception as ex:
                self.tracker.on_printer_connection(False, f"{type(ex).__name__}: {ex}")
                log.warning("Printer connection failed: %s", ex)
                time.sleep(10)

    def start(self):
        threading.Thread(target=self.run, daemon=True, name="mqtt").start()
