#!/usr/bin/env python3
import sys
sys.path.insert(0, ".")
import re, sip, sms_ims

N = [0, 0]
def ok(c, m):
    N[0] += 1
    if c: N[1] += 1; print("  ok  ", m)
    else: print("  FAIL", m)

print("== SMS-SUBMIT TPDU (TS 23.040) ==")
t = sms_ims.submit_tpdu("+123", "A")
ok(t.hex() == "0100039121f300000141", "TPDU +123 'A' = %s" % t.hex())
t2 = sms_ims.submit_tpdu("+123", "A", srr=True)
ok(t2[0] == 0x21, "SRR sets TP-SRR bit (fo=0x21): 0x%02x" % t2[0])
udl, ud = sms_ims.gsm7_pack("hello")
ok(udl == 5 and ud.hex() == "e8329bfd06", "GSM7 'hello' packs to e8329bfd06")

print("== RP address / RP-DATA (TS 24.011) ==")
rpa = sms_ims.rp_address("+8613800138000")
ok(rpa[0] == 0x08 and rpa[1] == 0x91, "RP-DA SMSC LV len=8 TON=0x91: %s" % rpa.hex())
ok(sms_ims.rp_address("") == b"\x00", "empty address -> length 0")
rp = sms_ims.build_rp_data_mo("+8613800138000", t, mr=7)
ok(rp[0] == 0x00, "RP-MTI MS->network = 0x00")
ok(rp[1] == 0x07, "RP-MR = 7")
ok(rp[2] == 0x00, "RP-OA length 0 (MO)")
ok(rp[3] == 0x08, "RP-DA length octet follows (SMSC)")
# after RP-OA(1) + RP-DA(1+8) the RP-UD length then TPDU
ud_off = 3 + 1 + 8
ok(rp[ud_off] == len(t) and rp[ud_off + 1:] == t, "RP-UD = len + exact TPDU (no IEI)")

print("== RP report parse ==")
a = sms_ims.parse_rp_report(bytes([0x03, 0x00]))
ok(a["type"] == "RP-ACK" and a["ok"] is True, "0x03 -> RP-ACK ok")
e = sms_ims.parse_rp_report(bytes([0x05, 0x00, 0x01, 0x6f]))
ok(e["type"] == "RP-ERROR" and e["ok"] is False and e["cause"] == 0x6f, "0x05 -> RP-ERROR cause 0x6f")

print("== SIP MESSAGE envelope ==")
AOR = "sip:+15550001111@ims.mnc010.mcc001.3gppnetwork.org"
msg = sms_ims.build_sip_message(AOR, "tel:+8613800138000", "10.1.2.3", 5060,
                                "<sip:scscf;lr;orig>", rp)
head = msg.split(b"\r\n\r\n", 1)[0].decode()
body = msg.split(b"\r\n\r\n", 1)[1]
ok(head.startswith("MESSAGE tel:+8613800138000 SIP/2.0"), "request line")
ok("Content-Type: application/vnd.3gpp.sms" in head, "content-type application/vnd.3gpp.sms")
ok("Route: <sip:scscf;lr;orig>" in head, "Route = Service-Route")
ok(("P-Preferred-Identity: <%s>" % AOR) in head, "P-Preferred-Identity = AOR")
ok("Content-Length: %d" % len(rp) in head, "Content-Length matches RP-DATA")
ok(body == rp, "binary body == RP-DATA bytes")

print("== mock send: 202 Accepted then inbound RP-ACK report ==")
out = []
def mk_report(ok_byte=0x03):
    return (b"MESSAGE sip:+15550001111@ims SIP/2.0\r\n"
            b"Via: SIP/2.0/UDP 10.5.0.1:5060;branch=z9hG4bKr\r\n"
            b"From: <sip:scsc@ims>;tag=net\r\nTo: <" + AOR.encode() + b">;tag=us\r\n"
            b"Call-ID: rep1\r\nCSeq: 1 MESSAGE\r\n"
            b"Content-Type: application/vnd.3gpp.sms\r\nContent-Length: 2\r\n\r\n"
            + bytes([ok_byte, 0x00]))
script = [b"SIP/2.0 202 Accepted\r\nCSeq: 1 MESSAGE\r\nContent-Length: 0\r\n\r\n", mk_report(0x03)]
def send(b): out.append(b)
def recv(t): return script.pop(0) if script else None
d = sms_ims.SMSoIP(AOR, "10.1.2.3", 5060, "<sip:scscf;lr;orig>", send, recv, log=lambda *a: None)
res = d.send_sms("+15550001111", "ril4 self-test", "+8613800138000", srr=True)
ok(res["submitted"], "SIP MESSAGE accepted (202)")
ok(res["acked"], "RP-ACK submit report received")
ok(res["report"]["type"] == "RP-ACK", "report parsed as RP-ACK")
ok(any(b.startswith(b"MESSAGE ") for b in out), "a SIP MESSAGE was sent")
ok(any(b.startswith(b"SIP/2.0 200") for b in out), "inbound report answered 200 OK")

print("== mock send: RP-ERROR report ==")
out.clear()
script[:] = [b"SIP/2.0 202 Accepted\r\nCSeq: 1 MESSAGE\r\nContent-Length: 0\r\n\r\n",
             mk_report(0x05)[:-2] + bytes([0x05, 0x00, 0x01, 0x26])]  # cause 0x26
# rebuild report with 4-byte RP-ERROR body + correct content-length
err = (b"MESSAGE sip:x SIP/2.0\r\nVia: SIP/2.0/UDP 10.5.0.1:5060;branch=b\r\n"
       b"From: <sip:scsc@ims>;tag=n\r\nTo: <" + AOR.encode() + b">;tag=u\r\n"
       b"Call-ID: e1\r\nCSeq: 1 MESSAGE\r\nContent-Type: application/vnd.3gpp.sms\r\n"
       b"Content-Length: 4\r\n\r\n" + bytes([0x05, 0x00, 0x01, 0x26]))
script[:] = [b"SIP/2.0 202 Accepted\r\nCSeq: 1 MESSAGE\r\nContent-Length: 0\r\n\r\n", err]
res = d.send_sms("+15550001111", "x", "+8613800138000")
ok(res["submitted"] and not res["acked"], "submitted but not acked (RP-ERROR)")
ok(res["report"]["type"] == "RP-ERROR" and res["report"]["cause"] == 0x26, "RP-ERROR cause 0x26 parsed")

print("== MT: decode Android's real delivered SMS (Telstra, 2026-12-04) ==")
android_mt_body = bytes.fromhex("01d007911614786007f00027040b911604000000f000006221401110410416"
                                "613759fe4e935bf2b219d4a683c66138bd2e2f03")
mt = sms_ims.parse_rp_data_mt(android_mt_body)
ok(mt["mr"] == 0xd0 and mt["smsc"] == "+61418706700", "RP-DATA MT: reference d0 from the SMSC")
ok(sms_ims.parse_deliver(mt["tpdu"]) == {"sender": "+61400000000", "text": "android-ref mt capture", "kind": "deliver"},
   "SMS-DELIVER sender + GSM-7 text")
ok(sms_ims.build_rp_ack_mo(0xd0).hex() == "02d041020000", "RP-ACK bytes identical to Android's")
ok(sms_ims.parse_deliver(bytes([0x06, 0x00]))["kind"] == "status-report", "status report recognised, not decoded as text")

# Alphanumeric sender: TP-OA of a live Telstra delivery from "AussieBB" (2026-12-04),
# type-of-address 0xD0 (TON 5), 14 semi-octets of GSM 7-bit packed text
ALPHA_SENDER_OA = bytes.fromhex("c1fa7c9e2e0b85")
ALPHA_TPDU = bytes([0x04, 14, 0xD0]) + ALPHA_SENDER_OA + bytes([0x00, 0x00]) + bytes(7) + bytes([2]) + sms_ims.gsm7_pack("hi")[1]
ok(sms_ims.parse_deliver(ALPHA_TPDU)["sender"] == "AussieBB", "alphanumeric sender decoded as its name, not as digits")
ok(sms_ims.parse_deliver(ALPHA_TPDU)["text"] == "hi", "text after an alphanumeric sender still decodes")

print("== MT flow: inbound MESSAGE -> 200 (with To tag) + RP-ACK MESSAGE to the gateway ==")
gateway = "sip:+61418706489@NH5Z-nmi03.connect.telstra.com"
mt_request = (b"MESSAGE sip:505@[::1]:7901 SIP/2.0\r\nVia: SIP/2.0/TCP [::2]:10100;branch=z9hG4bKmt\r\n"
              b"To: <sip:+61400000000@connect.telstra.com>\r\nFrom: <" + gateway.encode() + b">;tag=gw\r\n"
              b"Call-ID: mt-call-1\r\nCSeq: 1 MESSAGE\r\nP-Asserted-Identity: <" + gateway.encode() + b">\r\n"
              b"Content-Type: application/vnd.3gpp.sms\r\nContent-Length: %d\r\n\r\n" % len(android_mt_body)
              + android_mt_body)
out.clear(); script[:] = [mt_request]
d = sms_ims.SMSoIP(AOR, "::1", 7901, "<sip:[::2]:10100;lr>", send, recv, log=lambda *a: None,
                   transport="TCP", extra_headers=["Security-Verify: x"])
got = d.receive(0.5)
ok(got and got[0]["text"] == "android-ref mt capture", "receive() returns the delivered SMS")
ok(out[0].startswith(b"SIP/2.0 200") and re.search(rb"To: <[^>]+>;tag=", out[0]), "200 OK carries a To tag")
ack = out[1] if len(out) > 1 else b""
ok(ack.startswith(b"MESSAGE " + gateway.encode() + b" SIP/2.0"), "RP-ACK MESSAGE goes to P-Asserted-Identity")
ok(b"In-Reply-To: mt-call-1" in ack and b"Security-Verify: x" in ack, "RP-ACK has In-Reply-To + sec-agree headers")
ok(ack.endswith(bytes.fromhex("02d041020000")), "RP-ACK body for reference d0")

print("== IPv6 bearer: SIP host:port is bracketed (RFC 3261) ==")
local_v6, port = "2001:8004:1ace:cb0c:740c:5974:55e7:2c7", 5060
msg = sms_ims.build_sip_message("sip:+61400000000@x", "tel:+61418706700", local_v6, port, None, b"\x00")
ok(b"Via: SIP/2.0/UDP [%s]:5060;" % local_v6.encode() in msg, "MESSAGE Via brackets the IPv6 address")
dialog = sip.new_dialog("sip:505010000000000@ims.example", "ims.example", local_v6, port)
reg = sip.build_register(dialog)
ok("<sip:505010000000000@[%s]:5060>" % local_v6 in reg, "REGISTER Contact brackets the IPv6 address")
ok(sip.hostport("10.5.1.2", 5060) == "10.5.1.2:5060", "IPv4 host:port unchanged")

print("== +sip.instance from the modem IMEI (RFC 7254) ==")
modem_imei_reply = "00000000000000000"          # real MISC_ME_SN digits (test_ril4 fixture)
ok(sip.imei_instance(modem_imei_reply) == "urn:gsma:imei:00000000-000000-0", "TAC-SNR-0 like Android's instance")
ok(sip.imei_instance("1234") is None, "too few digits -> None (caller falls back)")
reg_text = sip.build_register(sip.new_dialog("sip:u@h", "h", "10.0.0.1", 5060, instance="urn:gsma:imei:1-2-0"))
ok('+sip.instance="<urn:gsma:imei:1-2-0>"' in reg_text and sip.MMTEL_ICSI in reg_text and "Allow: INVITE" in reg_text,
   "REGISTER Contact carries instance + MMTel ICSI, plus Allow")

ua_dialog = sip.new_dialog("sip:u@h", "h", "10.0.0.1", 5060, user_agent="Example UA 1.0")
ok("User-Agent: Example UA 1.0" in sip.build_register(ua_dialog), "User-Agent sent when configured")
ok("User-Agent" not in reg_text, "no User-Agent unless configured")
android_pani = "3GPP-E-UTRAN-FDD;utran-cell-id-3gpp=5050120127d25d15"   # Android's protected REGISTER
ok("P-Access-Network-Info: " + android_pani in sip.build_register(ua_dialog, pani=android_pani), "PANI sent when given")

print("\n%d/%d passed" % (N[1], N[0]))
sys.exit(0 if N[1] == N[0] else 1)
