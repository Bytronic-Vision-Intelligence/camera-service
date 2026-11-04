"""Publish a service's own log records over MQTT, on <project>/<service>/<service_id>/logs.

PROOF OF CONCEPT (2026-11-04, Churchill). The topic and payload below are not yet
in a definition document; agree them there before other services adopt this
(programming rules R7.6).

Opt-in: nothing is published unless the config sets `logging.mqtt_level`, so a
project that does not want logs on the broker is unaffected. Records still go to
stdout through logging_setup as before; this handler is added beside that one.

Payload (JSON), readable by both consumers as they are today:
    {"level": "ERROR", "message": "...", "text": "ERROR: ...",
     "service": "database", "service_id": "database_1", "logger": "...",
     "date_time": "2026-11-04T17:11:46.234"}
- ui-service's log_display shows `text` (text_key: text) and labels the line with
  the topic's service_id segment.
- logging-service's parse_line reads `level` and `message` from a JSON packet.
"""

from __future__ import annotations

import logging
import threading
from contextlib import suppress
from datetime import datetime
from typing import Any, Callable

from mqtt_client import MQTTClient, MQTTConfig
from mqtt_client.exceptions import MQTTClientError

#: Records from these loggers are never published: the MQTT client logs its own
#: publishes, so forwarding them would log every log line again, forever.
SKIPPED_LOGGERS = ("mqtt_client", "paho")

#: Topic segment after <project>/<service>/<service_id>.
LOGS_TOPIC_SUFFIX = "logs"

#: Pass as `extra=LOCAL_ONLY` to keep one record off MQTT; it still goes to stdout and
#: the log file at its real level, e.g. logger.info("Packet is %.2f MB", size, extra=LOCAL_ONLY)
LOCAL_ONLY = {"mqtt_publish": False}

Publish = Callable[[str, dict[str, Any]], None]


class MqttLogHandlerClass(logging.Handler):
    """A logging handler that publishes each record at or above its level to one topic."""

    def __init__(self, publish: Publish, topic: str, service: str, service_id: str,
                 level: int | str = logging.WARNING) -> None:
        super().__init__(level)
        self.publish = publish
        self.topic = topic
        self.service = service
        self.service_id = service_id
        self.dropped_count = 0
        #: disconnects the handler's own client; set by from_config
        self.close_client: Callable[[], None] | None = None
        self._publishing = threading.local()

    @classmethod
    def from_config(cls, config: dict[str, Any], service: str,
                    service_id: str | None = None) -> MqttLogHandlerClass | None:
        """Build and connect the handler from a service config, or None when it is not enabled.

        Uses its own MQTT connection, so log traffic never shares a lock or a
        reconnect with the service's own client. A broker that is down at
        start-up only disables log publishing; it never stops the service.

        Args:
            config: the whole service config (project, service_id, mqtt, logging).
            service: the service name used in the topic, e.g. "database".
            service_id: this instance's id; default config["service_id"], else "<service>_1".
        Returns:
            the handler, already connected, or None when logging.mqtt_level is not set.
        """
        level = (config.get("logging") or {}).get("mqtt_level")
        if level is None:
            return None
        # "mqtt" is the common layout; "broker_details" is the older one some services still read
        mqtt = config.get("mqtt") or config.get("broker_details") or {}
        project = config.get("project", "project")
        service_id = service_id or config.get("service_id") or f"{service}_1"
        client = MQTTClient(MQTTConfig(host=mqtt["mqtt_ip"], port=int(mqtt["mqtt_port"])))
        try:
            client.connect()
        except Exception as error:   # any connection failure: run without MQTT logs
            logging.getLogger(__name__).warning(
                "Log publishing disabled: could not connect to %s:%s (%r)",
                mqtt.get("mqtt_ip"), mqtt.get("mqtt_port"), error)
            return None

        def publish(topic: str, payload: dict[str, Any]) -> None:
            client.publish(topic, payload, qos=0, wait_for_publish=False)

        topic = f"{project}/{service}/{service_id}/{LOGS_TOPIC_SUFFIX}"
        handler = cls(publish, topic, service, service_id, str(level).upper())
        handler.close_client = client.disconnect
        return handler

    @classmethod
    def attach(cls, config: dict[str, Any], service: str,
               service_id: str | None = None) -> MqttLogHandlerClass | None:
        """from_config, then add the handler to the root logger, so every module's records reach it.

        Call after logging_setup.configure(), which replaces the root handlers.
        """
        handler = cls.from_config(config, service, service_id)
        if handler is None:
            return None
        logging.getLogger().addHandler(handler)
        logging.getLogger(__name__).info(
            "Publishing %s and above to %s", logging.getLevelName(handler.level), handler.topic)
        return handler

    def payload(self, record: logging.LogRecord) -> dict[str, Any]:
        """The JSON published for one record."""
        message = record.getMessage()
        if record.exc_info:
            message = f"{message} ({record.exc_info[0].__name__}: {record.exc_info[1]})"
        return {
            "level": record.levelname,
            "message": message,
            "text": f"{record.levelname}: {message}",
            "service": self.service,
            "service_id": self.service_id,
            "logger": record.name,
            "date_time": datetime.fromtimestamp(record.created).isoformat(timespec="milliseconds"),
        }

    def emit(self, record: logging.LogRecord) -> None:
        """Publish the record; never block the caller or raise (R5.4, R3.8)."""
        if record.name.startswith(SKIPPED_LOGGERS) or getattr(self._publishing, "active", False):
            return
        if getattr(record, "mqtt_publish", True) is False:   # logged with extra=LOCAL_ONLY
            return
        self._publishing.active = True
        try:
            self.publish(self.topic, self.payload(record))
        except Exception:   # disconnected or a broker error: drop this line, keep the service running
            self.dropped_count += 1
        finally:
            self._publishing.active = False

    def close(self) -> None:
        """Disconnect the handler's own client when logging shuts down (R5.5)."""
        if self.close_client is not None:
            with suppress(MQTTClientError):   # the broker went first; nothing left to close
                self.close_client()
        super().close()
