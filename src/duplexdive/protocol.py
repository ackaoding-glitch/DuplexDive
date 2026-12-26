"""Multiplexed 13-byte Binary Framing & Zero-Wait 60ms Opus Codec for DuplexDive.

Single full-duplex WebSocket `/ws/dive` multiplexes JSON control envelopes with
low-overhead binary media frames (`>BdI`: `kind:uint8, ts:float64, seq:uint32`):
  - kind = 1 (`KIND_SCREEN_JPEG`): Linux X11 desktop or Shadow Xephyr JPEG frame
  - kind = 4 (`KIND_OPUS16K_IN`):  60ms 16kHz VoIP Opus mic frame (~16 kbps)
  - kind = 5 (`KIND_OPUS16K_OUT`): 60ms 16kHz VoIP Opus streaming TTS frame
"""

from __future__ import annotations

import struct
from typing import Iterator

MEDIA_HEADER = struct.Struct(">BdI")

KIND_SCREEN_JPEG = 1
KIND_OPUS16K_IN = 4
KIND_OPUS16K_OUT = 5

OPUS_SR = 16000
OPUS_FRAME_MS = 60
OPUS_FRAME_SAMPLES = 960
OPUS_FRAME_BYTES = OPUS_FRAME_SAMPLES * 2  # 1920 bytes PCM16LE


def pack_media(kind: int, ts: float, seq: int, payload: bytes) -> bytes:
    return MEDIA_HEADER.pack(int(kind), float(ts), int(seq) & 0xFFFFFFFF) + payload


def unpack_media(raw: bytes) -> tuple[int, float, int, bytes]:
    if len(raw) < MEDIA_HEADER.size:
        raise ValueError(f"media frame too short ({len(raw)} < {MEDIA_HEADER.size})")
    kind, ts, seq = MEDIA_HEADER.unpack_from(raw)
    return int(kind), float(ts), int(seq), raw[MEDIA_HEADER.size :]


class Opus60msStreamEncoder:
    """16kHz PCM16LE -> 60ms Opus encoder with Sample-0 zero-wait onset preroll."""

    def __init__(self, bitrate: int = 16000, zero_wait_first_frame: bool = True) -> None:
        import opuslib

        self.enc = opuslib.Encoder(OPUS_SR, 1, opuslib.APPLICATION_VOIP)
        self.enc.bitrate = int(bitrate)
        self.zero_wait_first_frame = bool(zero_wait_first_frame)
        self.buf = bytearray()
        self.frames_emitted = 0

    def reset(self) -> None:
        self.buf.clear()
        self.frames_emitted = 0

    def feed_pcm16(self, pcm16: bytes) -> list[bytes]:
        if not pcm16:
            return []
        usable = len(pcm16) - (len(pcm16) % 2)
        if usable <= 0:
            return []
        self.buf.extend(pcm16[:usable])
        out: list[bytes] = []

        if (
            self.zero_wait_first_frame
            and self.frames_emitted == 0
            and (OPUS_FRAME_BYTES // 2) <= len(self.buf) < OPUS_FRAME_BYTES
        ):
            need = OPUS_FRAME_BYTES - len(self.buf)
            if need % 2 == 1:
                need += 1
            first_pcm = (b"\x00" * need) + bytes(self.buf)
            self.buf.clear()
            out.append(self.enc.encode(first_pcm[:OPUS_FRAME_BYTES], OPUS_FRAME_SAMPLES))
            self.frames_emitted += 1
            return out

        while len(self.buf) >= OPUS_FRAME_BYTES:
            chunk = bytes(self.buf[:OPUS_FRAME_BYTES])
            del self.buf[:OPUS_FRAME_BYTES]
            out.append(self.enc.encode(chunk, OPUS_FRAME_SAMPLES))
            self.frames_emitted += 1
        return out

    def flush(self) -> list[bytes]:
        if not self.buf:
            return []
        rem = bytes(self.buf) + (b"\x00" * (OPUS_FRAME_BYTES - len(self.buf)))
        self.buf.clear()
        self.frames_emitted += 1
        return [self.enc.encode(rem[:OPUS_FRAME_BYTES], OPUS_FRAME_SAMPLES)]


class Opus60msDecoder:
    """16kHz mono 60ms Opus -> PCM16LE decoder."""

    def __init__(self) -> None:
        import opuslib

        self.dec = opuslib.Decoder(OPUS_SR, 1)

    def decode(self, opus_packet: bytes) -> bytes:
        if not opus_packet:
            return b""
        return self.dec.decode(opus_packet, OPUS_FRAME_SAMPLES)


def iter_pcm16_frames(pcm16: bytes, frame_bytes: int = OPUS_FRAME_BYTES) -> Iterator[bytes]:
    for off in range(0, len(pcm16) - frame_bytes + 1, frame_bytes):
        yield pcm16[off : off + frame_bytes]
