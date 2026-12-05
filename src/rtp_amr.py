#!/usr/bin/env python3
"""AMR / AMR-WB over RTP (RFC 4867): depacketize recorded RTP into a storage file (.amr/.awb,
playable with ffmpeg), read storage files, and packetize frames for sending.
Usage: rtp_amr.py capture.rtp out.amr|out.awb"""
import json, struct, sys

# speech bits per frame type (TS 26.101 / 26.201); SID 8 (NB) / 9 (WB); 14/15 = lost / no data
CODECS = {
    "AMR": {"magic": b"#!AMR\n", "clock": 8000, "frame_samples": 160,
            "bits": {0: 95, 1: 103, 2: 118, 3: 134, 4: 148, 5: 159, 6: 204, 7: 244, 8: 39, 14: 0, 15: 0}},
    "AMR-WB": {"magic": b"#!AMR-WB\n", "clock": 16000, "frame_samples": 320,
               "bits": {0: 132, 1: 177, 2: 253, 3: 285, 4: 317, 5: 365, 6: 397, 7: 461, 8: 477, 9: 40,
                        14: 0, 15: 0}},
}
NO_DATA = 15
NO_MODE_REQUEST = 15                                  # CMR value: no codec mode request
RTP_HEADER_LEN = 12

class BitReader:
    def __init__(self, data):
        self.data, self.pos = data, 0
    def read(self, nbits):
        value = 0
        for _ in range(nbits):
            byte = self.data[self.pos // 8] if self.pos // 8 < len(self.data) else 0
            value = (value << 1) | ((byte >> (7 - self.pos % 8)) & 1)
            self.pos += 1
        return value
    def read_bytes_of_bits(self, nbits):
        """nbits as MSB-first bytes, zero padded to a whole octet."""
        out = bytearray()
        for start in range(0, nbits, 8):
            take = min(8, nbits - start)
            out.append(self.read(take) << (8 - take))
        return bytes(out)

class BitWriter:
    def __init__(self):
        self.bits = []
    def write(self, value, nbits):
        self.bits += [(value >> (nbits - 1 - i)) & 1 for i in range(nbits)]
    def write_bits_of(self, data, nbits):
        self.bits += [(data[i // 8] >> (7 - i % 8)) & 1 for i in range(nbits)]
    def pad_to_octet(self):
        self.bits += [0] * (-len(self.bits) % 8)
    def to_bytes(self):
        self.pad_to_octet()
        return bytes(int("".join(map(str, self.bits[i:i + 8])), 2) for i in range(0, len(self.bits), 8))

def rtp_payload(packet):
    """-> (seq, payload) or None. Skips CSRCs and header extension."""
    if len(packet) < RTP_HEADER_LEN or packet[0] >> 6 != 2:
        return None
    csrc, has_ext = packet[0] & 0x0f, packet[0] & 0x10
    seq = struct.unpack(">H", packet[2:4])[0]
    off = RTP_HEADER_LEN + 4 * csrc
    if has_ext and len(packet) >= off + 4:
        off += 4 + 4 * struct.unpack(">H", packet[off + 2:off + 4])[0]
    payload = packet[off:]
    if packet[0] & 0x20 and payload:                 # padding
        payload = payload[:-payload[-1]]
    return seq, payload

def frames(payload, octet_align, codec="AMR-WB"):
    """RTP payload -> [(frame_type, quality, speech_bytes)]."""
    frame_bits = CODECS[codec]["bits"]
    reader = BitReader(payload)
    reader.read(8 if octet_align else 4)             # CMR (+ 4 reserved bits when octet-aligned)
    tocs, more = [], True
    while more:
        more = bool(reader.read(1))
        frame_type, quality = reader.read(4), reader.read(1)
        if octet_align:
            reader.read(2)
        tocs.append((frame_type, quality))
    out = []
    for frame_type, quality in tocs:
        out.append((frame_type, quality, reader.read_bytes_of_bits(frame_bits.get(frame_type, 0))))
        if octet_align and reader.pos % 8:
            reader.read(8 - reader.pos % 8)
    return out

def packetize(frame_type, quality, speech, octet_align, codec="AMR"):
    """One frame -> RTP payload (CMR = no request, single TOC)."""
    nbits = CODECS[codec]["bits"][frame_type]
    writer = BitWriter()
    writer.write(NO_MODE_REQUEST, 4)
    if octet_align:
        writer.write(0, 4)
    writer.write(0, 1); writer.write(frame_type, 4); writer.write(quality, 1)
    if octet_align:
        writer.write(0, 2)
    writer.write_bits_of(speech, nbits)
    return writer.to_bytes()

def storage_frame(frame_type, quality, speech):
    return bytes([(frame_type << 3) | (quality << 2)]) + speech

def read_storage(path):
    """.amr/.awb file -> (codec, [(frame_type, quality, speech_bytes)])."""
    data = open(path, "rb").read()
    codec = next((c for c, spec in CODECS.items() if data.startswith(spec["magic"])), None)
    if codec is None:
        raise ValueError("%s is not an AMR/AMR-WB storage file" % path)
    pos, out, bits = len(CODECS[codec]["magic"]), [], CODECS[codec]["bits"]
    while pos < len(data):
        header = data[pos]
        frame_type, quality = (header >> 3) & 0x0f, (header >> 2) & 1
        size = (bits.get(frame_type, 0) + 7) // 8
        out.append((frame_type, quality, data[pos + 1:pos + 1 + size]))
        pos += 1 + size
    return codec, out

def convert(capture_path, out_path):
    """Recorded RTP -> storage file. -> (packets, frames, gaps_filled)."""
    with open(capture_path, "rb") as f:
        if f.readline() != b"RTPREC1\n":
            raise ValueError("not an rtp_record capture")
        meta = json.loads(f.readline())
        packets = []
        while True:
            head = f.read(2)
            if len(head) < 2:
                break
            packets.append(f.read(struct.unpack(">H", head)[0]))
    codec = meta.get("codec", "AMR-WB")
    out, count, gaps, last_seq = [CODECS[codec]["magic"]], 0, 0, None
    for packet in packets:
        parsed = rtp_payload(packet)
        if parsed is None or packet[1] & 0x7f != meta["pt"]:
            continue                                  # not our voice payload (e.g. DTMF)
        seq, payload = parsed
        if last_seq is not None:
            missing = (seq - last_seq - 1) & 0xffff
            if missing < 50:                          # larger jumps are a reset, not loss
                out += [storage_frame(NO_DATA, 0, b"")] * missing
                gaps += missing
        last_seq = seq
        for frame in frames(payload, meta["octet_align"], codec):
            out.append(storage_frame(*frame))
            count += 1
    with open(out_path, "wb") as f:
        f.write(b"".join(out))
    return len(packets), count, gaps

if __name__ == "__main__":
    print("packets %d, frames %d, gaps filled %d" % convert(sys.argv[1], sys.argv[2]))
