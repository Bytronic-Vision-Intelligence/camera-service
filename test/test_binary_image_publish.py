"""Trial raw-bytes image publishing: the packet format, the publish result and PublishState's use of it."""

from __future__ import annotations

import base64
import json

import cv2
import numpy as np
import pytest
from mqtt_client import MQTTPublishError

from dependencies.image_functions import encode_image_to_bytes, parse_image_outputs
from dependencies.image_strips import encode_strips
from dependencies.mqtt.binary_image_packet_class import BinaryImagePacketClass
from dependencies.mqtt.binary_publish_functions import publish_image_bytes
from dependencies.state_machine.publish_state import PublishState
from test_publish_state import _Machine


def _packet(strips=(b"\x89PNG-top", b"\x89PNG-bottom")) -> BinaryImagePacketClass:
    return BinaryImagePacketClass(message_id="uid-1", image_id="default", strips=tuple(strips))


# ---- packet format -----------------------------------------------------------

def test_packet_round_trips_ids_and_strips_unchanged():
    packet = _packet()

    parsed = BinaryImagePacketClass.from_bytes(packet.to_bytes())

    assert parsed == packet


def test_message_id_is_read_from_the_header_without_the_image():
    wire = _packet((b"x" * 1_000_000,)).to_bytes()

    header, body_start = BinaryImagePacketClass.read_header(wire)

    assert header["message_id"] == "uid-1"
    assert len(wire) - body_start == 1_000_000


def test_packet_carries_no_base64_overhead():
    image = b"y" * 300_000

    wire = _packet((image,)).to_bytes()

    assert len(wire) < len(image) + 200


@pytest.mark.parametrize("wire, reason", [
    (b"BIM", "shorter than"),
    (b"XXXX\x01\x00\x00\x00\x02{}", "expected"),
    (b"BIMG\x09\x00\x00\x00\x02{}", "version 9"),
    (b"BIMG\x01\x00\x00\x00\x50{}", "runs past"),
    (b"BIMG\x01\x00\x00\x00\x02[]", "not a JSON object"),
])
def test_malformed_prefix_or_header_is_rejected(wire, reason):
    with pytest.raises(ValueError, match=reason):
        BinaryImagePacketClass.from_bytes(wire)


def test_truncated_image_bytes_are_rejected():
    wire = _packet().to_bytes()

    with pytest.raises(ValueError, match="follow the header"):
        BinaryImagePacketClass.from_bytes(wire[:-1])


# ---- publish function ----------------------------------------------------------

class _RecordingClient:
    def __init__(self, error=None):
        self.published = []
        self.error = error

    def publish(self, topic, payload):
        if self.error:
            raise self.error
        self.published.append((topic, payload))


def test_publish_sends_the_packet_bytes_and_returns_true():
    client = _RecordingClient()

    sent = publish_image_bytes(client, "site/camera/colour_1/image/bytes", _packet())

    assert sent is True
    assert client.published == [("site/camera/colour_1/image/bytes", _packet().to_bytes())]


def test_publish_failure_returns_false_instead_of_raising():
    client = _RecordingClient(error=MQTTPublishError("broker gone"))

    sent = publish_image_bytes(client, "site/camera/colour_1/image/bytes", _packet())

    assert sent is False


# ---- PublishState ---------------------------------------------------------------

def _publish(publish_bytes, strips=1, client_error=None):
    machine = _Machine(is_archived=False)
    machine.image_outputs = [{"id": "default", "image_type": "uint8", "image_format": None,
                              "topic_end": None, "strips": strips, "publish_bytes": publish_bytes}]
    if client_error:
        machine.mqtt_client.publish = _failing_for_bytes(machine.mqtt_client, client_error)
    image = np.arange(64 * 48 * 3, dtype=np.uint8).reshape(64, 48, 3)
    state = PublishState(machine, {"image": image, "capture_time": "now"})
    state.enter()
    state.tick()
    return machine, image


def _failing_for_bytes(client, error):
    original = client.publish

    def publish(topic, message):
        if isinstance(message, bytes):
            raise error
        original(topic, message)
    return publish


def test_with_publish_bytes_the_bytes_go_first_then_the_packet_with_image_true():
    machine, _ = _publish(publish_bytes=True)

    topics = [topic for topic, _ in machine.mqtt_client.published]
    packet = machine.mqtt_client.published[1][1]

    assert topics == ["site/camera/colour_1/image/bytes", "site/camera/colour_1/image"]
    assert packet["image"] is True
    assert packet["message_id"] == "uid-1"
    assert packet["bytes_keys"] == ["image"]


def test_bytes_packet_carries_the_message_id_and_decodes_to_the_published_image():
    machine, image = _publish(publish_bytes=True, strips=4)

    parsed = BinaryImagePacketClass.from_bytes(machine.mqtt_client.published[0][1])
    pieces = [cv2.imdecode(np.frombuffer(strip, np.uint8), cv2.IMREAD_UNCHANGED) for strip in parsed.strips]

    assert parsed.message_id == "uid-1"
    assert len(parsed.strips) == 4
    assert np.vstack(pieces).shape == image.shape   # uint8 goes out as JPEG, so compare shape, not pixels


def test_bytes_are_the_same_encoded_image_the_base64_packet_carries():
    with_bytes, _ = _publish(publish_bytes=True, strips=4)
    with_text, _ = _publish(publish_bytes=False, strips=4)

    strips = BinaryImagePacketClass.from_bytes(with_bytes.mqtt_client.published[0][1]).strips
    text = with_text.mqtt_client.published[0][1]["image"]

    assert "|".join(base64.b64encode(s).decode("ascii") for s in strips) == text


def test_failed_bytes_publish_still_sends_the_packet_with_image_false():
    machine, _ = _publish(publish_bytes=True, client_error=MQTTPublishError("broker gone"))

    published = machine.mqtt_client.published

    assert len(published) == 1
    assert published[0][1]["image"] is False


def test_without_publish_bytes_the_packet_is_unchanged_base64_text():
    machine, image = _publish(publish_bytes=False, strips=2)

    published = machine.mqtt_client.published
    expected = encode_strips(image, 2, lambda piece: encode_image_to_bytes(piece, np.uint8))

    assert len(published) == 1
    assert json.dumps(published[0][1])  # still plain JSON
    assert published[0][1]["image"] == expected


# ---- config -------------------------------------------------------------------------

def test_publish_bytes_defaults_to_off():
    outputs = parse_image_outputs([{"default": {"image_type": "uint8"}}])

    assert outputs[0]["publish_bytes"] is False


def test_publish_bytes_must_be_true_or_false():
    with pytest.raises(ValueError, match="publish_bytes for 'default' must be true or false"):
        parse_image_outputs([{"default": {"image_type": "uint8", "publish_bytes": "yes"}}])
