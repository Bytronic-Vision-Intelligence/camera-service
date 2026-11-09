"""An image sent over MQTT as raw bytes, with the ids needed to pair it with its JSON packet.

Layout (all integers big-endian):

    offset  size  field
    0       4     MAGIC b"BIMG"
    4       1     FORMAT_VERSION
    5       4     header length N
    9       N     header, UTF-8 JSON: {"message_id": ..., "image_id": ..., "strip_lengths": [...]}
    9 + N   ...   the encoded strips (PNG/JPEG bytes), top to bottom, back to back

A receiver reads the 9-byte prefix and the small header to get the message_id
without touching the image, and cuts the strips by ``strip_lengths`` (one entry
for an image sent in one piece). No base64 anywhere.
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass

MAGIC = b"BIMG"
FORMAT_VERSION = 1
#: magic (4 bytes), format version (1 byte), header length (4 bytes)
PREFIX = struct.Struct(">4sBI")


@dataclass(frozen=True)
class BinaryImagePacketClass:
    message_id: str | None
    image_id: str
    strips: tuple[bytes, ...]

    def to_bytes(self) -> bytes:
        """The wire form: prefix, JSON header, then the strips back to back."""
        header = json.dumps(
            {"message_id": self.message_id, "image_id": self.image_id,
             "strip_lengths": [len(strip) for strip in self.strips]},
            separators=(",", ":"),
        ).encode("utf-8")
        return b"".join((PREFIX.pack(MAGIC, FORMAT_VERSION, len(header)), header, *self.strips))

    @property
    def size_bytes(self) -> int:
        return sum(len(strip) for strip in self.strips)

    @staticmethod
    def read_header(payload: bytes) -> tuple[dict, int]:
        """The header and the offset where the image bytes start; raises ValueError if malformed."""
        if len(payload) < PREFIX.size:
            raise ValueError(f"Binary image packet is {len(payload)} bytes, shorter than its {PREFIX.size}-byte prefix")
        magic, version, header_length = PREFIX.unpack_from(payload)
        if magic != MAGIC:
            raise ValueError(f"Binary image packet starts with {magic!r}, expected {MAGIC!r}")
        if version != FORMAT_VERSION:
            raise ValueError(f"Binary image packet format version {version} is not supported (expected {FORMAT_VERSION})")
        body_start = PREFIX.size + header_length
        if body_start > len(payload):
            raise ValueError(f"Binary image packet header length {header_length} runs past the end of the packet")
        try:
            header = json.loads(payload[PREFIX.size:body_start].decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("Binary image packet header is not valid JSON") from error
        if not isinstance(header, dict):
            raise ValueError("Binary image packet header is not a JSON object")
        return header, body_start

    @classmethod
    def from_bytes(cls, payload: bytes) -> BinaryImagePacketClass:
        """Parse the wire form; raises ValueError if it is malformed or truncated."""
        header, offset = cls.read_header(payload)
        lengths = header.get("strip_lengths")
        if not isinstance(lengths, list) or not lengths or not all(
                isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in lengths):
            raise ValueError(f"Binary image packet strip_lengths {lengths!r} is not a list of byte counts")
        if offset + sum(lengths) != len(payload):
            raise ValueError(f"Binary image packet strips total {sum(lengths)} bytes, "
                             f"but {len(payload) - offset} bytes follow the header")
        strips = []
        for length in lengths:
            strips.append(payload[offset:offset + length])
            offset += length
        return cls(message_id=header.get("message_id"), image_id=str(header.get("image_id")), strips=tuple(strips))
