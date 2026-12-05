#!/usr/bin/env python3
"""Offline validation of ril4 against the REAL frames captured this session (no device).
Ground truth from cap/*: IMEI fetch, serving-network, live IMS_REGI, live AKA request shape."""
import sys, ril4
from ril4 import build, Frame, split_frames, parse_serial, parse_serving_network, parse_aka, GET, SET

ok = 0; fail = 0
def check(name, cond, detail=""):
    global ok, fail
    if cond: ok += 1; print("  PASS", name)
    else: fail += 1; print("  FAIL", name, detail)

def mkframe(mseq, aseq, main, sub, typ, payload):
    L = 7 + len(payload)
    return bytes([L & 0xff, L >> 8, mseq, aseq, main, sub, typ]) + payload

print("== encode: IMEI request (MISC/ME_SN type=1) ==")
enc = build(0xA1, 0x0A, 0x03, GET, b"\x01")
check("IMEI req bytes", enc.hex(" ") == "08 00 a1 00 0a 03 02 01", enc.hex(" "))

print("== parse: real IMEI response ==")
imei_payload = b"\x01\x11" + b"00000000000000000" + b"\x00" * 15
f = Frame(mkframe(0x3c, 0xa1, 0x0A, 0x03, GET, imei_payload))
check("IMEI parsed", parse_serial(f) == "00000000000000000", repr(parse_serial(f)))

print("== parse: real serving-network response (PLMN 44011 Rakuten) ==")
sn_payload = bytes.fromhex("0506213434303131230000000091b4104039")
f = Frame(mkframe(0x3a, 0xa0, 0x08, 0x03, GET, sn_payload))
sn = parse_serving_network(f)
check("PLMN=44011", sn["plmn"] == "44011", repr(sn))
check("MCC=440/MNC=11", sn["mcc"] == "440" and sn["mnc"] == "11", repr(sn))

print("== encode: IMS_REGI matches the live frame ==")
# live: 0d 00 63 00 16 08 03 | 01 0b 00 00 06 00  (state1 mask0x0b type0 ecmp0 rat6 ext0)
enc = build(0x63, 0x16, 0x08, SET, bytes([0x01, 0x0b, 0x00, 0x00, 0x06, 0x00]))
check("IMS_REGI bytes", enc.hex(" ") == "0d 00 63 00 16 08 03 01 0b 00 00 06 00", enc.hex(" "))

print("== encode: AKA request shape matches live (len42, 02 10 RAND 10 AUTN) ==")
rand = bytes(range(16)); autn = bytes(range(0x80, 0x90))
payload = bytes([0x02, len(rand)]) + rand + bytes([len(autn)]) + autn
enc = build(0x5c, 0x05, 0x09, GET, payload)
check("AKA req len=42", (enc[0] | enc[1] << 8) == 42, len(enc))
check("AKA req header+prefix", enc[:9].hex(" ") == "2a 00 5c 00 05 09 02 02 10", enc[:9].hex(" "))

print("== parse: AKA response (synthetic, spec layout RES/CK/IK/Kc) ==")
res, ck, ik, kc = bytes(8), bytes(range(16)), bytes(range(16, 32)), bytes(8)
akp = bytes([0x02, 0x02]) + bytes([8]) + res + bytes([16]) + ck + bytes([16]) + ik + bytes([8]) + kc
f = Frame(mkframe(0xde, 0x5c, 0x05, 0x09, GET, akp))
a = parse_aka(f)
check("AKA res/ck/ik/kc lengths", len(a["res"]) == 8 and len(a["ck"]) == 16 and len(a["ik"]) == 16 and len(a["kc"]) == 8, {k: len(v) for k, v in a.items() if isinstance(v, bytes)})
check("AKA ck/ik values", a["ck"] == ck and a["ik"] == ik)

print("== transport: aseq correlation + frame splitting ==")
# a response correlates when its aseq == request mseq
fr = Frame(mkframe(0x10, 0x5c, 0x05, 0x09, GET, akp))
check("aseq echoes req mseq", fr.aseq == 0x5c)
buf = mkframe(1, 2, 0x08, 3, 2, b"\xaa") + mkframe(3, 4, 0x0a, 3, 2, b"\xbb\xcc")
frs = split_frames(buf)
check("split 2 frames", len(frs) == 2 and frs[0].main == 0x08 and frs[1].main == 0x0a, [repr(x) for x in frs])

print("== mseq rolls and never 0/0xff ==")
r = ril4.Ril4.__new__(ril4.Ril4); r._mseq = 253
seq = [r._next_mseq() for _ in range(5)]
check("mseq wrap skips 0", 0 not in seq and 0xff not in seq, seq)

print("== MODEM_SLOT env forces which umts_ipcN open_active tries ==")
import os
tried_devices = []
def record_exists(path):
    tried_devices.append(path); return False     # pretend absent so nothing is opened
real_exists = os.path.exists
os.path.exists = record_exists
os.environ["MODEM_SLOT"] = "0"
try: ril4.Ril4.open_active()
except OSError: pass                              # expected: no device answered
check("MODEM_SLOT=0 tries only umts_ipc0", tried_devices == ["/dev/umts_ipc0"], tried_devices)
os.environ["MODEM_SLOT"] = "7"
try: ril4.Ril4.open_active(); rejected = False
except ValueError: rejected = True
check("MODEM_SLOT=7 rejected", rejected)
del os.environ["MODEM_SLOT"]
os.path.exists = real_exists

print("== 0x0d/09 data-call info: IPv6 (real Telstra IMS frame, 2026-12-04) ==")
# First 0x8a bytes of the live frame; the rest (MTU + zero padding) is irrelevant to the parser.
telstra_frame = bytes.fromhex(
    "4001c0000d090306c6230000000065a8f46765a8f465000000000000000000000000000000000000000020018004"
    "1acecb0c740c597455e702c720018006352140020007e1c00000001320018006352040020007e1c00000000f0000"
    "0000000000000000000000000000200180042c420b160000000000000001200180042d430c000000000000000000")
# Android's LinkProperties named 2001:8006:... as P-CSCF and 2001:8004:2c42/2d43 as DNS.
expected_local = "2001:8004:1ace:cb0c:740c:5974:55e7:2c7"
expected_pcscf = ["2001:8006:3521:4002:7:e1c0:0:13", "2001:8006:3520:4002:7:e1c0:0:f"]
addrs = ril4.parse_data_call_addrs(telstra_frame)
check("IPv6 local address", addrs["local_ip"] == expected_local, addrs)
check("IPv6 P-CSCF pair (not the DNS pair)", addrs["pcscf"] == expected_pcscf, addrs)

print("== parse_data_call_info: both families + DNS (same live Telstra frame) ==")
info = ril4.parse_data_call_info(telstra_frame)
check("cid 6, no IPv4 address on this bearer", info["cid"] == 6 and info["v4"] is None, info)
check("IPv4 DNS still filled in (Telstra's resolvers)", info["dns4"] == ["101.168.244.103", "101.168.244.101"], info["dns4"])
check("IPv6 local as above", info["v6"] == expected_local, info)
check("IPv6 DNS = Android's LinkProperties DNS pair",
      info["dns6"] == ["2001:8004:2c42:b16::1", "2001:8004:2d43:c00::"], info["dns6"])

print("== 0x0d/09 data-call info: IPv4 (synthetic, HK-capture offsets 10 / 30 / 34) ==")
v4_frame = bytearray(140)
v4_frame[10:14] = bytes([10, 5, 1, 2])          # local
v4_frame[30:34] = bytes([10, 5, 236, 174])      # P-CSCF 1
v4_frame[34:38] = bytes([10, 5, 236, 166])      # P-CSCF 2
addrs = ril4.parse_data_call_addrs(bytes(v4_frame))
check("IPv4 preferred when present", addrs == {"local_ip": "10.5.1.2", "pcscf": ["10.5.236.174", "10.5.236.166"]}, addrs)

print("== discover_pcscf skips 0x0d/09 frames that carry no P-CSCF ==")
internet_frame = bytearray(140); internet_frame[:7] = bytes([140, 0, 1, 0, 0x0D, 0x09, 3])
internet_frame[10:14] = bytes([10, 194, 141, 225])   # internet context: IP, no P-CSCF
ims_frame = telstra_frame + bytes(140 - len(telstra_frame))
r = ril4.Ril4.__new__(ril4.Ril4)
r.unsol = [Frame(ims_frame), Frame(bytes(internet_frame))]   # internet frame arrives last
disc = r.discover_pcscf(trigger=False)
check("IMS P-CSCF found despite a later internet frame", disc and disc["pcscf"] == expected_pcscf, disc)
check("cid comes from the frame (byte 7 = 6), not the caller", disc["cid"] == 6, disc)

print("== PANI from the modem's PS NET_REGIST (live Telstra reply, 2026-12-04) ==")
netreg_ps = bytes.fromhex("21030200000029 5dd20700122001 0100a9000000".replace(" ", ""))
# Android's own PANI on this eNB: ...5050120127d25d15 (same TAC 2012, eNB 7d25d, other sector)
check("PANI = PLMN + TAC + ECI", ril4.lte_pani(netreg_ps, "505", "01") ==
      "3GPP-E-UTRAN-FDD;utran-cell-id-3gpp=5050120127d25d29", ril4.lte_pani(netreg_ps, "505", "01"))
check("short reply -> None", ril4.lte_pani(b"\x21\x03", "505", "01") is None)

print("== GEN_RES (0x80/01) matched to the SET it answers (live reply to IMS_PDN 0x16/06) ==")
gen_res = Frame(mkframe(226, 155, 0x80, 0x01, 2, bytes.fromhex("1606030080")))
check("GEN_RES answers 0x16/06", ril4.is_gen_res_for(gen_res, 0x16, 0x06))
check("not an answer to 0x16/01", not ril4.is_gen_res_for(gen_res, 0x16, 0x01))
check("status byte 0x00 = ok", ril4.gen_res_status(gen_res) == 0x00)

print("== discover_pcscf: fixed IMS cid, stale context cleared, other cids ignored ==")
ims_frame_ims = bytearray(ims_frame); ims_frame_ims[7] = ril4.IMS_CID   # live frame (cid 6) moved to IMS_CID
ims_frame_ims = Frame(bytes(ims_frame_ims))
ims_frame_cid7 = bytearray(ims_frame); ims_frame_cid7[7] = 7
sent_frames = []
r = ril4.Ril4.__new__(ril4.Ril4); r._mseq = 0
r.unsol = [Frame(bytes(ims_frame_cid7))]                 # stale frame from an earlier activation
r.send_raw = sent_frames.append
r._collect = lambda secs, main=None, sub=None: (
    [Frame(bytes(ims_frame_cid7)), ims_frame_ims] if main == 0x0D else [])
disc = r.discover_pcscf()
sent_ops = [(f[4], f[5], f[7], f[8]) for f in sent_frames]   # main, sub, payload[0], payload[1]
cid = ril4.IMS_CID
check("deactivate (0), define, activate as IMS (3), all on IMS_CID",
      sent_ops == [(0x0D, 0x04, ril4.PDP_DEACTIVATE, cid), (0x0D, 0x01, 0x01, cid), (0x0D, 0x04, ril4.PDP_ACTIVATE_IMS, cid)],
      sent_ops)
check("result comes from the IMS_CID frame, not the stale cid 7 one", disc and disc["cid"] == cid, disc)

print("== radio_on sends rild's bring-up frames in order (att.trace) ==")
sent_frames = []
r = ril4.Ril4.__new__(ril4.Ril4); r._mseq = 0
r.send_raw = sent_frames.append
r._collect = lambda secs, main=None, sub=None: []
r.radio_on()
expected_radio_on = [
    ril4.build(1, 0x01, 0x09, ril4.SET, b"\x01"),          # PWR_ENABLE_MODEM
    ril4.build(2, 0x05, 0x0d, ril4.SET, b"\x01"),          # SEC_SIM_POWER on
    ril4.build(3, 0x01, 0x07, ril4.EXEC, b"\x01\x00"),     # PWR_PHONE_STATE 1
    ril4.build(4, 0x01, 0x07, ril4.EXEC, b"\x02\x02"),     # PWR_PHONE_STATE 2 = radio ON
]
check("enable modem, SIM power, phone state 1, phone state 2", sent_frames == expected_radio_on,
      [f.hex() for f in sent_frames])

print("\n%d passed, %d failed" % (ok, fail))
sys.exit(1 if fail else 0)
