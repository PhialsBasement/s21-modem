#!/usr/bin/env python3
"""Offline checks for ap_voice: RTP in -> frames to the decoder (with loss concealment), encoder
output -> RTP out, and the encoder mode chosen from the far end's mode-set. Fake codec, no device."""
import struct, sys
sys.path.insert(0, ".")
import ap_voice, rtp_amr

passed = failed = 0
def check(name, cond, detail=""):
    global passed, failed
    if cond: passed += 1; print("  PASS", name)
    else: failed += 1; print("  FAIL", name, detail)

PCM_PER_FRAME = b"\x01\x00" * ap_voice.FRAME_SAMPLES

class FakeCodec:
    """Records what it decodes; encodes every frame as mode-2 silence-like bits."""
    def __init__(self):
        self.decoded = []
    def decode(self, storage_frame):
        self.decoded.append(storage_frame)
        return PCM_PER_FRAME
    def encode(self, pcm, mode):
        speech = bytes((rtp_amr.CODECS["AMR-WB"]["bits"][mode] + 7) // 8)
        return rtp_amr.storage_frame(mode, 1, speech)
    def close(self):
        pass

VOICE_PT, OTHER_PT = 104, 101                                # 101 = telephone-event (DTMF)
MODE_12_65K = 2
voice = ap_voice.ApVoice(sock=None, remote=("2001:db8::1", 5000), payload_type=VOICE_PT, octet_align=False,
                         mode=MODE_12_65K, codec=FakeCodec())

def rtp(seq, pt, payload):
    return struct.pack(">BBHII", 0x80, pt, seq, 0, 1) + payload

speech = bytes((rtp_amr.CODECS["AMR-WB"]["bits"][MODE_12_65K] + 7) // 8)
payload = rtp_amr.packetize(MODE_12_65K, 1, speech, False, "AMR-WB")

print("== downlink ==")
seq, pcm = voice.play_packet(rtp(100, VOICE_PT, payload), None)
check("one voice packet -> one decoded 20 ms frame", seq == 100 and pcm == PCM_PER_FRAME, (seq, len(pcm)))
check("decoder gets the 3GPP storage frame (header FT 2, Q 1)", voice.codec.decoded[-1][0] == (2 << 3) | (1 << 2),
      voice.codec.decoded[-1][:1].hex())
check("DTMF packets are not played", voice.play_packet(rtp(101, OTHER_PT, b"\x01\x02\x03\x04"), 100) is None)
LOST = 2
seq, pcm = voice.play_packet(rtp(100 + LOST + 1, VOICE_PT, payload), 100)
check("2 lost packets -> 2 concealed frames + the received one",
      len(pcm) == (LOST + 1) * ap_voice.FRAME_BYTES and voice.codec.decoded[-3][0] >> 3 == rtp_amr.NO_DATA,
      len(pcm))

print("== uplink ==")
packet = voice.rtp_packet(voice.codec.encode(PCM_PER_FRAME, MODE_12_65K), seq=7, timestamp=640, ssrc=9, first=True)
version, marker_pt, out_seq, out_ts, out_ssrc = struct.unpack(">BBHII", packet[:12])
check("RTP header: v2, marker on first, voice PT, seq/ts/ssrc as given",
      (version, marker_pt, out_seq, out_ts, out_ssrc) == (0x80, 0x80 | VOICE_PT, 7, 640, 9))
check("payload parses back to the encoded frame", rtp_amr.frames(packet[12:], False, "AMR-WB") == [(MODE_12_65K, 1, speech)])

print("== encoder mode from the far end's fmtp ==")
check("mode-set=0,1,2 -> 2", ap_voice.encoder_mode("mode-set=0,1,2; mode-change-capability=2") == 2)
check("no mode-set -> default 2", ap_voice.encoder_mode("octet-align=0") == ap_voice.DEFAULT_MODE)
check("mode-set=0,1,2,8 -> 8", ap_voice.encoder_mode("mode-set=0,1,2,8") == 8)

print("== DTMF (RFC 4733) ==")
DTMF_PT, DTMF_CLOCK = 100, 16000
STEP = DTMF_CLOCK * ap_voice.FRAME_SAMPLES // ap_voice.RATE   # 320 units = one 20 ms frame
dtmf = ap_voice.ApVoice(sock=None, remote=("2001:db8::1", 5000), payload_type=VOICE_PT, octet_align=False,
                        mode=MODE_12_65K, codec=FakeCodec())
check("no telephone-event negotiated -> digits refused", dtmf.send_dtmf("1") is False)
dtmf.enable_dtmf(DTMF_PT, DTMF_CLOCK)
check("digits accepted once negotiated", dtmf.send_dtmf("1#") is True)
FRAMES_PER_DIGIT = ap_voice.DTMF_TONE_FRAMES + ap_voice.DTMF_END_REPEATS + ap_voice.DTMF_GAP_FRAMES
packets = [dtmf.next_packet(PCM_PER_FRAME) for _ in range(2 * FRAMES_PER_DIGIT + 1)]
def fields(p):
    _v, m_pt, seq, ts, _ssrc = struct.unpack(">BBHII", p[:12])
    return m_pt & 0x7f, bool(m_pt & 0x80), seq, ts, p[12:]
f = [fields(p) for p in packets]
tone = f[:ap_voice.DTMF_TONE_FRAMES]
check("digit 1: 5 tone packets on the telephone-event PT, marker on the first only",
      [x[0] for x in tone] == [DTMF_PT] * 5 and [x[1] for x in tone] == [True, False, False, False, False])
check("event 1, volume 10, duration growing 320..1600, one timestamp for the whole event",
      [struct.unpack(">BBH", x[4]) for x in tone] == [(1, 10, STEP * (i + 1)) for i in range(5)]
      and len({x[3] for x in tone}) == 1)
end = f[5:8]
check("end packet (E bit) sent 3 times with the final duration",
      [struct.unpack(">BBH", x[4]) for x in end] == [(1, 0x80 | 10, STEP * 5)] * 3)
check("then 2 voice frames as the gap", [x[0] for x in f[8:10]] == [VOICE_PT, VOICE_PT])
check("digit # follows as event 11 with its own timestamp",
      struct.unpack(">BBH", f[10][4])[0] == 11 and f[10][1] and f[10][3] == f[0][3] + 10 * ap_voice.FRAME_SAMPLES)
check("sequence numbers rise by one per packet", all((b[2] - a[2]) & 0xffff == 1 for a, b in zip(f, f[1:])))
check("voice resumes after the last digit", f[-1][0] == VOICE_PT)

print("== SDP: telephone-event at the voice clock ==")
import sip_call
offer = sip_call.build_sdp_offer("2001:db8::1", 50000, preconditions=False)
check("our offer carries telephone-event/16000 for AMR-WB", "a=rtpmap:100 telephone-event/16000" in offer)
ANSWER = ("v=0\r\nc=IN IP6 2001:db8::2\r\nm=audio 4000 RTP/AVP 104 101 100\r\na=rtpmap:104 AMR-WB/16000/1\r\n"
          "a=rtpmap:101 telephone-event/8000\r\na=rtpmap:100 telephone-event/16000\r\n")
media = sip_call.parse_sdp_media(ANSWER)
check("the 16 kHz telephone-event is chosen for AMR-WB even when listed later",
      media["dtmf_pt"] == 100 and media["dtmf_clock"] == 16000, media)

print("\n%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
