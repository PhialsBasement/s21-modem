#!/usr/bin/env python3
"""Offline checks: AMR-WB RTP depacketizing (RFC 4867), .awb output, the RTP recorder."""
import json, os, shutil, socket, struct, subprocess, sys, tempfile, time
sys.path.insert(0, ".")
import rtp_amr
from rtp_record import RtpRecorder
from rtp_send import RtpSender

passed = failed = 0
def check(name, cond, detail=""):
    global passed, failed
    if cond: passed += 1; print("  PASS", name)
    else: failed += 1; print("  FAIL", name, detail)

class BitWriter(rtp_amr.BitWriter):
    write_bytes_bits = rtp_amr.BitWriter.write_bits_of
    def bytes(self): return self.to_bytes()

MODE8_BITS = rtp_amr.CODECS["AMR-WB"]["bits"][8]                 # 477 bits = 23.85 kbit/s
speech = bytes((i * 37 + 11) & 0xff for i in range(60))
def expected_speech(data, nbits):
    w = BitWriter(); w.write_bytes_bits(data, nbits); return w.bytes()

print("== bandwidth-efficient payload (what Telstra chose: PT 104) ==")
w = BitWriter(); w.write(15, 4); w.write(0, 1); w.write(8, 4); w.write(1, 1); w.write_bytes_bits(speech, MODE8_BITS)
got = rtp_amr.frames(w.bytes(), octet_align=False)
check("one mode-8 frame, Q=1", [(f, q) for f, q, _ in got] == [(8, 1)], got)
check("speech bits recovered exactly", got[0][2] == expected_speech(speech, MODE8_BITS))

print("== two frames in one bandwidth-efficient payload ==")
w = BitWriter(); w.write(15, 4)
w.write(1, 1); w.write(2, 4); w.write(1, 1)          # F=1: another TOC follows
w.write(0, 1); w.write(8, 4); w.write(1, 1)
w.write_bytes_bits(speech, rtp_amr.CODECS["AMR-WB"]["bits"][2]); w.write_bytes_bits(speech[::-1], MODE8_BITS)
got = rtp_amr.frames(w.bytes(), octet_align=False)
check("frame types 2 then 8", [f for f, _, _ in got] == [2, 8])
check("second frame bits intact", got[1][2] == expected_speech(speech[::-1], MODE8_BITS))

print("== octet-aligned payload ==")
payload = bytes([0xf0, (8 << 3) | (1 << 2)]) + expected_speech(speech, MODE8_BITS)
got = rtp_amr.frames(payload, octet_align=True)
check("octet-aligned mode-8 frame", got == [(8, 1, expected_speech(speech, MODE8_BITS))])

print("== capture file -> .awb (gap filled with NO_DATA) -> ffmpeg ==")
tmp = tempfile.mkdtemp()
capture, awb = os.path.join(tmp, "c.rtp"), os.path.join(tmp, "c.awb")
w = BitWriter(); w.write(15, 4); w.write(0, 1); w.write(8, 4); w.write(1, 1); w.write_bytes_bits(speech, MODE8_BITS)
voice_payload, voice_pt = w.bytes(), 104
def rtp(seq, pt=voice_pt, payload=voice_payload):
    return struct.pack(">BBHII", 0x80, pt, seq, seq * 320, 0x1234) + payload
with open(capture, "wb") as f:
    f.write(b"RTPREC1\n" + json.dumps({"pt": voice_pt, "octet_align": False}).encode() + b"\n")
    for packet in (rtp(1), rtp(2), rtp(3, pt=101, payload=b"\x01\x0a\x00\xa0"), rtp(4)):   # seq 3 = DTMF
        f.write(struct.pack(">H", len(packet)) + packet)
packets, frame_count, gaps = rtp_amr.convert(capture, awb)
check("4 packets read, 3 voice frames, DTMF skipped -> 1 gap filled", (packets, frame_count, gaps) == (4, 3, 1),
      (packets, frame_count, gaps))
data = open(awb, "rb").read()
check(".awb magic + first frame header 0x44", data.startswith(b"#!AMR-WB\n\x44"))
if shutil.which("ffmpeg"):
    probe = subprocess.run(["ffmpeg", "-v", "error", "-i", awb, "-f", "s16le", "-"], capture_output=True)
    expected_samples = 4 * 320                       # 4 frames x 20 ms at 16 kHz
    check("ffmpeg decodes it: 4 x 20 ms", probe.returncode == 0 and len(probe.stdout) // 2 == expected_samples,
          (probe.returncode, len(probe.stdout) // 2, probe.stderr[:200]))

print("== AMR-NB: packetize -> depacketize round trip (what the uplink test sends) ==")
nb_speech = bytes((i * 53 + 7) & 0xff for i in range(31))
nb_bits = rtp_amr.CODECS["AMR"]["bits"][7]          # 244 bits = 12.2 kbit/s
for octet_align in (False, True):
    payload = rtp_amr.packetize(7, 1, expected_speech(nb_speech, nb_bits), octet_align, "AMR")
    back = rtp_amr.frames(payload, octet_align, "AMR")
    check("mode-7 frame survives (%s)" % ("octet-aligned" if octet_align else "bandwidth-efficient"),
          back == [(7, 1, expected_speech(nb_speech, nb_bits))], back)
nb_file = os.path.join(tmp, "t.amr")
with open(nb_file, "wb") as f:
    f.write(b"#!AMR\n" + rtp_amr.storage_frame(7, 1, expected_speech(nb_speech, nb_bits)) * 3)
codec, nb_frames = rtp_amr.read_storage(nb_file)
check("storage reader: AMR, 3 frames", codec == "AMR" and len(nb_frames) == 3)

print("== recorder captures packets from a real UDP socket ==")
rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); rx.bind(("127.0.0.1", 0))
rec = RtpRecorder(rx, os.path.join(tmp, "r.rtp"), voice_pt, False); rec.start()
tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
for seq in (1, 2, 3):
    tx.sendto(rtp(seq), rx.getsockname())
time.sleep(0.5)
check("3 packets recorded", rec.stop() == 3)
check("recording converts", rtp_amr.convert(os.path.join(tmp, "r.rtp"), awb)[1] == 3)
print("== loopback: sender (storage file, 20 ms pacing) -> recorder -> identical frames ==")
tone_frames = [(7, 1, expected_speech(bytes((i * 7 + k) & 0xff for k in range(31)), nb_bits)) for i in range(10)]
with open(nb_file, "wb") as f:
    f.write(b"#!AMR\n" + b"".join(rtp_amr.storage_frame(*fr) for fr in tone_frames))
rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); rx.bind(("127.0.0.1", 0))
recorded = os.path.join(tmp, "loop.rtp")
rec = RtpRecorder(rx, recorded, 102, False, "AMR"); rec.start()
started = time.monotonic()
sender = RtpSender(tx, rx.getsockname(), 102, nb_file, octet_align=False); sender.start()
sender._thread.join()
elapsed = time.monotonic() - started
time.sleep(0.3); rec.stop()
check("10 packets in ~200 ms (20 ms pacing)", sender.sent == 10 and 0.17 < elapsed < 0.35, (sender.sent, elapsed))
out_amr = os.path.join(tmp, "loop.amr")
rtp_amr.convert(recorded, out_amr)
check("received frames identical to the file", rtp_amr.read_storage(out_amr) == ("AMR", tone_frames))
shutil.rmtree(tmp)

print("\n%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
