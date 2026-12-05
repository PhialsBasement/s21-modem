#!/usr/bin/env python3
"""Byte-exact checks of ims_media builders against Android's live 0x16 sequence for a call to
101 on Telstra (2026-12-04, ipc_cap.py). No device."""
import sys
sys.path.insert(0, ".")
import ims_media as m

passed = failed = 0
def check(name, built, captured_hex):
    global passed, failed
    ok = built.hex() == captured_hex
    if ok: passed += 1; print("  PASS", name)
    else: failed += 1; print("  FAIL", name, "\n    built    %s\n    captured %s" % (built.hex(), captured_hex))

# Values of that call: our IMS address, the SBC media address, ports from SDP, AMR-WB 116, DTMF 111.
LOCAL_IP = "2001:8004:1ad0:309b:cd9d:6a73:e42a:a9d4"
REMOTE_IP = "2001:8006:3521:4012:7:e1c0:0:14"
LOCAL_RTP, REMOTE_RTP = 1234, 17768
VOICE_PT, DTMF_PT = 116, 111
CAPTURED = {
    "pdn":      "02200180041ad0309bcd9d6a73e42aa9d4070000006c74655f696d7300000000000000000001",
    "create":   "0001000000000000000000000000000000000000000000000000000000000000000000000000000000000000013a00",
    "address":  "0003d3046945d20468450220018006352140120007e1c00000001402200180041ad0309bcd9d6a73e42aa9d4013a00",
    "codec":    "00ff2100000774803e0010000014140100000000000001000000070074" + "00" * 29,
    "dtmf":     "006f00803e6f",
    "start":    "01000301",
    "stop":     "02000301",
    "release":  "0002ffffffffffffffffff00000000000000000000000000000000ff00000000000000000000000000000000ff3a00",
}

print("== builders reproduce Android's frames ==")
check("IMS_PDN 0x16/06", m.pdn(LOCAL_IP), CAPTURED["pdn"])
check("channel create 0x16/01", m.channel_create(), CAPTURED["create"])
check("channel addresses 0x16/01 (RTCP = RTP+1)", m.channel_addresses(LOCAL_IP, LOCAL_RTP, REMOTE_IP, REMOTE_RTP), CAPTURED["address"])
check("codec AMR-WB pt 116 0x16/02", m.codec_amr_wb(VOICE_PT), CAPTURED["codec"])
check("DTMF pt 111 @16 kHz 0x16/04", m.dtmf(DTMF_PT, 16000), CAPTURED["dtmf"])
check("RTP start 0x16/03", m.rtp_media(m.RTP_START), CAPTURED["start"])
check("RTP stop 0x16/03", m.rtp_media(m.RTP_STOP), CAPTURED["stop"])
check("channel release 0x16/01", m.channel_release(), CAPTURED["release"])

print("== sequence order matches Android's ==")
order = [sub for sub, _ in m.start_sequence(LOCAL_IP, LOCAL_RTP, REMOTE_IP, REMOTE_RTP, VOICE_PT, DTMF_PT)]
expected = [0x12, 0x06, 0x01, 0x01, 0x02, 0x04, 0x05, 0x03]
if order == expected: passed += 1; print("  PASS start order 12,06,01,01,02,04,05,03")
else: failed += 1; print("  FAIL start order", order)
stop = [(sub, p.hex()) for sub, p in m.stop_sequence()]
if stop == [(0x03, CAPTURED["stop"]), (0x01, CAPTURED["release"]), (0x12, "00")]: passed += 1; print("  PASS stop sequence")
else: failed += 1; print("  FAIL stop sequence", stop)
try:
    m.pdn("10.0.0.1"); passed_v4 = False
except ValueError:
    passed_v4 = True
if passed_v4: passed += 1; print("  PASS IPv4 refused (layout not decoded)")
else: failed += 1; print("  FAIL IPv4 not refused")

print("\n%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
