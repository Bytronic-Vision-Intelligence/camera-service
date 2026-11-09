"""Trial: publish an image as raw bytes instead of base64 inside JSON.

Once proven, this moves into the shared mqtt_client library.
"""

from __future__ import annotations

import logging

from mqtt_client import MQTTClientError

from .binary_image_packet_class import BinaryImagePacketClass

logger = logging.getLogger(__name__)

#: The bytes go on ``<image topic>/<BYTES_TOPIC_END>``, next to the JSON packet's topic.
BYTES_TOPIC_END = "bytes"


def publish_image_bytes(client, topic: str, packet: BinaryImagePacketClass) -> bool:
    """Publish ``packet`` as raw bytes; True once the client has queued it, False if it could not.

    The caller sends the result as the JSON packet's ``image`` value, so a
    receiver knows whether to wait for the bytes.
    """
    try:
        client.publish(topic, packet.to_bytes())
    except MQTTClientError as error:
        logger.warning("Image %s for %s (%d bytes) not published on %s: %s",
                       packet.image_id, packet.message_id, packet.size_bytes, topic, error)
        return False
    return True
