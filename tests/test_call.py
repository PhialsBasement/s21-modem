#!/usr/bin/env python3
"""Offline validation of sip_call: builders + the full MO-call state machine against a
scripted mock P-CSCF. No hardware. Run: python3 test_call.py"""
import sys, re
sys.path.insert(0, ".")
import sip, sip_call

N = [0, 0]
def ok(c, m):
    N[0] += 1
    if c: N[1] += 1; print("  ok  ", m)
    else: print("  FAIL", m)

class Cfg:
    impu = "sip:001010123456789@ims.mnc010.mcc001.3gppnetwork.org"
    home = "ims.mnc010.mcc001.3gppnetwork.org"
    local_ip = "10.20.30.40"; local_port = 5060; pcscf = "10.5.236.174"; pcscf_port = 5060

REG200 = (
    "SIP/2.0 200 OK\r\n"
    "P-Associated-URI: <sip:+15550001111@ims.mnc010.mcc001.3gppnetwork.org>, <tel:+15550001111>\r\n"
    "Service-Route: <sip:scscf.home.net;lr;orig>\r\n"
    "Contact: <sip:001010123456789@10.20.30.40:5060>;expires=600000\r\n\r\n")

print("== SDP offer ==")
sdp = sip_call.build_sdp_offer("10.20.30.40", 50010, preconditions=True)
ok("m=audio 50010 RTP/AVP 104" in sdp, "m-line with AMR-WB payload 104")
ok("a=rtpmap:104 AMR-WB/16000/1" in sdp, "AMR-WB rtpmap")
ok("a=rtpmap:101 telephone-event/8000" in sdp, "DTMF telephone-event")
ok("a=curr:qos local none" in sdp and "a=des:qos mandatory local sendrecv" in sdp, "preconditions present")
sdp_np = sip_call.build_sdp_offer("10.20.30.40", 50010, preconditions=False)
ok("a=curr:qos" not in sdp_np, "preconditions omitted when disabled")

print("== INVITE ==")
drv = sip_call.CallDriver(Cfg(), transport=None, reg_200=REG200, log=lambda *a: None)
ok(drv.from_aor == "sip:+15550001111@ims.mnc010.mcc001.3gppnetwork.org", "From AOR from P-Associated-URI")
ok(drv.service_route == "<sip:scscf.home.net;lr;orig>", "Service-Route captured")
d = sip_call.CallDialog(Cfg(), drv.from_aor, drv.contact_user, drv.service_route)
inv = d.build_invite("tel:+15559990000", sdp, pani="3GPP-E-UTRAN-FDD; utran-cell-id-3gpp=00101...", preconditions=True)
ok(inv.startswith("INVITE tel:+15559990000 SIP/2.0"), "request line")
ok("Route: <sip:scscf.home.net;lr;orig>" in inv, "Route = Service-Route")
ok(re.search(r"From: <%s>;tag=" % re.escape(drv.from_aor), inv) is not None, "From has our AOR + tag")
ok("CSeq: 1 INVITE" in inv, "CSeq INVITE")
ok(sip_call.MMTEL_ICSI in inv and "Accept-Contact" in inv, "MMTel ICSI feature tag + Accept-Contact")
ok("P-Preferred-Identity: <%s>" % drv.from_aor in inv, "P-Preferred-Identity")
ok("Require: precondition" in inv, "Require: precondition")
ok("Content-Type: application/sdp" in inv and inv.rstrip().endswith("sendrecv"), "SDP body attached")
clen = int(re.search(r"Content-Length: (\d+)", inv).group(1))
ok(clen == len(sdp.encode()), "Content-Length matches SDP (%d)" % clen)

print("== in-dialog builders ==")
RESP183 = (
    "SIP/2.0 183 Session Progress\r\n"
    "Via: %s\r\n" % d.invite_via +
    "Record-Route: <sip:pcscf.visited.net;lr>, <sip:scscf.home.net;lr>\r\n"
    "From: <%s>;tag=%s\r\n" % (drv.from_aor, d.from_tag) +
    "To: <tel:+15559990000>;tag=remote99\r\n"
    "CSeq: 1 INVITE\r\nRequire: 100rel\r\nRSeq: 7\r\n"
    "Contact: <sip:peer@10.9.9.9:5060>\r\n\r\n"
    "v=0\r\na=sendrecv\r\n")
d.learn_dialog(RESP183)
ok(d.to_tag == "remote99", "learned To-tag")
ok(d.route_set == ["<sip:scscf.home.net;lr>", "<sip:pcscf.visited.net;lr>"], "route set = Record-Route reversed")
ok(d.remote_target == "sip:peer@10.9.9.9:5060", "remote target = peer Contact")
prack = d.build_prack(RESP183)
ok(prack.startswith("PRACK sip:peer@10.9.9.9:5060"), "PRACK to remote target")
ok("RAck: 7 1 INVITE" in prack, "RAck = RSeq + INVITE CSeq")
ok("To: <sip:peer@10.9.9.9:5060>;tag=remote99" in prack, "PRACK To has to-tag")
ok("Route: <sip:scscf.home.net;lr>" in prack, "PRACK uses dialog route set")
upd = d.build_update(sip_call.sdp_preconditions_met("10.20.30.40", 50010))
ok(upd.startswith("UPDATE sip:peer@10.9.9.9:5060") and "a=curr:qos local sendrecv" in upd, "UPDATE with met precondition")
ack = d.build_ack("SIP/2.0 200 OK\r\nTo: <tel:+15559990000>;tag=remote99\r\n\r\n")
ok(ack.startswith("ACK sip:peer@10.9.9.9:5060") and "CSeq: 1 ACK" in ack, "ACK uses INVITE CSeq number")
cancel = d.build_cancel()
ok(cancel.startswith("CANCEL tel:+15559990000") and "CSeq: 1 CANCEL" in cancel, "CANCEL matches INVITE")
ok(("Via: " + d.invite_via) in cancel, "CANCEL top Via == INVITE Via")
ok(";tag=" not in cancel.split("To:",1)[1].split("\r\n",1)[0], "CANCEL To has no tag")
nak = d.build_ack_nonok("SIP/2.0 487 Request Terminated\r\nTo: <tel:+15559990000>;tag=rt1\r\n\r\n")
ok(nak.startswith("ACK tel:+15559990000") and "To: <tel:+15559990000>;tag=rt1" in nak, "non-2xx ACK to-tag from response")

print("== full MO call vs scripted mock P-CSCF (ring + CANCEL) ==")
class MockTx:
    """Scripts a P-CSCF: replies to our sends with a queued sequence."""
    def __init__(self, script): self.out = []; self.q = list(script)
    def send(self, m): self.out.append(m)
    def recv(self, t):
        return self.q.pop(0) if self.q else None

def mk(code, reason, cseq="1 INVITE", extra="", to_tag="rem1", body=""):
    frm = "sip:+15550001111@ims.mnc010.mcc001.3gppnetwork.org"
    h = ("SIP/2.0 %d %s\r\nVia: SIP/2.0/UDP 10.20.30.40:5060;branch=z9hG4bKmock\r\n"
         "From: <%s>;tag=X\r\nTo: <tel:+15559990000>%s\r\n"
         "Call-ID: cid\r\nCSeq: %s\r\n%s"
         % (code, reason, frm, (";tag=" + to_tag) if to_tag else "", cseq, extra))
    if body: h += "Content-Length: %d\r\n\r\n%s" % (len(body), body)
    else: h += "Content-Length: 0\r\n\r\n"
    return h

# We can't pre-know branches, so MockTx just feeds canned messages in order regardless.
script = [
    mk(100, "Trying", to_tag=None),
    mk(183, "Session Progress",
       extra="Record-Route: <sip:pcscf;lr>, <sip:scscf;lr>\r\nRequire: 100rel\r\nRSeq: 1\r\nContact: <sip:peer@10.9.9.9>\r\n",
       body="v=0\r\nc=IN IP4 10.5.236.163\r\nm=audio 6000 RTP/AVP 104 101\r\na=rtpmap:104 AMR-WB/16000\r\na=sendrecv\r\n"),
    mk(200, "OK", cseq="2 PRACK"),
    mk(200, "OK", cseq="3 UPDATE"),
    mk(180, "Ringing", extra="Require: 100rel\r\nRSeq: 2\r\nContact: <sip:peer@10.9.9.9>\r\n"),
    mk(200, "OK", cseq="4 PRACK"),
    mk(200, "OK", cseq="1 CANCEL", to_tag=None),
    mk(487, "Request Terminated"),
]
tx = MockTx(script)
drv = sip_call.CallDriver(Cfg(), tx, REG200, log=lambda *a: None)
res = drv.place_call("+15559990000", preconditions=True, cancel_after_ring=True)
ok(res["trying"], "saw 100 Trying")
ok(res["progress"], "saw 183 session progress (media negotiated)")
ok(res["ringing"], "saw 180 ringing")
ok(res["negotiated"] and "AMR-WB" in res["negotiated"], "parsed negotiated media: %s" % res["negotiated"])
ok(res["pracks"] >= 1, "sent/acked PRACK (>=1): %d" % res["pracks"])
ok(res["updates"] >= 1, "UPDATE accepted (preconditions): %d" % res["updates"])
ok(res["cancelled"], "CANCEL issued")
ok(any(c.startswith("487") for c in res["codes"]), "487 teardown seen: %s" % res["codes"])
ok(any("CANCEL" in m.split('\r\n',1)[0] for m in tx.out), "a CANCEL was actually sent")
ok(any(m.startswith("ACK ") for m in tx.out), "487 was ACKed")

print("== full connect variant (answer -> ACK -> BYE) ==")
script2 = [
    mk(100, "Trying", to_tag=None),
    mk(183, "Session Progress",
       extra="Record-Route: <sip:scscf;lr>\r\nRequire: 100rel\r\nRSeq: 1\r\nContact: <sip:peer@10.9.9.9>\r\n",
       body="v=0\r\nm=audio 6000 RTP/AVP 104\r\na=sendrecv\r\n"),
    mk(200, "OK", cseq="2 PRACK"),
    mk(200, "OK", cseq="3 UPDATE"),
    mk(180, "Ringing", extra="RSeq: 2\r\nRequire: 100rel\r\nContact: <sip:peer@10.9.9.9>\r\n"),
    mk(200, "OK", cseq="4 PRACK"),
    mk(200, "OK", cseq="1 INVITE", extra="Contact: <sip:peer@10.9.9.9>\r\n"),
    mk(200, "OK", cseq="5 BYE"),
]
tx = MockTx(script2)
drv = sip_call.CallDriver(Cfg(), tx, REG200, log=lambda *a: None)
res = drv.place_call("+15559990000", preconditions=True, cancel_after_ring=False,
                     full_connect=True, talk_seconds=0)
ok(res["answered"], "call answered (200 to INVITE)")
ok(any(m.startswith("ACK ") for m in tx.out), "ACK sent on answer")
ok(any(m.startswith("BYE ") for m in tx.out), "BYE sent to hang up")
ok(res["bye_response"] == 200, "network's 200 to our BYE is awaited and reported")

print("== precondition-policy classifier ==")
ok(sip_call.classify_precondition_policy(421, "SIP/2.0 421 Extension Required\r\nRequire: precondition\r\n\r\n") == "demands", "421 Require:precondition -> demands")
ok(sip_call.classify_precondition_policy(420, "SIP/2.0 420 Bad Extension\r\nUnsupported: precondition\r\n\r\n") == "unsupported", "420 Unsupported:precondition -> unsupported")
ok(sip_call.classify_precondition_policy(580, "SIP/2.0 580 Precondition Failure\r\n\r\n") == "demands", "580 -> demands")
ok(sip_call.classify_precondition_policy(488, "SIP/2.0 488 Not Acceptable Here\r\nWarning: 370 x \"insufficient qos\"\r\n\r\n") == "demands", "488 qos Warning -> demands")
ok(sip_call.classify_precondition_policy(404, "SIP/2.0 404 Not Found\r\n\r\n") is None, "404 -> None (not a precond signal)")

print("== auto: plain fails 580 -> retry full -> progresses ==")
script3 = [
    # attempt 1 (plain): 100, then 580 Precondition Failure
    mk(100, "Trying", to_tag=None),
    mk(580, "Precondition Failure", to_tag="pf"),
    # attempt 2 (full preconditions): progresses to ringing
    mk(100, "Trying", to_tag=None),
    mk(183, "Session Progress",
       extra="Record-Route: <sip:scscf;lr>\r\nRequire: 100rel\r\nRSeq: 1\r\nContact: <sip:peer@10.9.9.9>\r\n",
       body="v=0\r\nc=IN IP4 10.5.236.163\r\nm=audio 6000 RTP/AVP 104\r\na=rtpmap:104 AMR-WB/16000\r\na=sendrecv\r\n"),
    mk(200, "OK", cseq="2 PRACK"),
    mk(200, "OK", cseq="3 UPDATE"),
    mk(180, "Ringing", extra="RSeq: 2\r\nRequire: 100rel\r\nContact: <sip:peer@10.9.9.9>\r\n"),
    mk(200, "OK", cseq="4 PRACK"),
    mk(200, "OK", cseq="1 CANCEL", to_tag=None),
    mk(487, "Request Terminated"),
]
tx = MockTx(script3)
drv = sip_call.CallDriver(Cfg(), tx, REG200, log=lambda *a: None)
res = drv.place_call("+15559990000", preconditions="auto", cancel_after_ring=True)
ok(res["policy"] == "mandatory-preconditions", "auto detected mandatory-preconditions: %s" % res["policy"])
ok(res["precondition_mode"] == "full", "final attempt used full preconditions")
ok(res["ringing"], "auto retry reached ringing")
invites = [m for m in tx.out if m.startswith("INVITE ")]
ok(len(invites) == 2, "two INVITEs sent (plain then full): %d" % len(invites))
ok("Require: precondition" not in invites[0] and "Require: precondition" in invites[1], "1st plain, 2nd full")

print("== auto: plain progresses -> simple-alerting, no retry ==")
script4 = [
    mk(100, "Trying", to_tag=None),
    mk(183, "Session Progress",
       extra="Record-Route: <sip:scscf;lr>\r\nRequire: 100rel\r\nRSeq: 1\r\nContact: <sip:peer@10.9.9.9>\r\n",
       body="v=0\r\nc=IN IP4 10.5.236.163\r\nm=audio 6000 RTP/AVP 104\r\na=rtpmap:104 AMR-WB/16000\r\na=sendrecv\r\n"),
    mk(200, "OK", cseq="2 PRACK"),
    mk(180, "Ringing", extra="RSeq: 2\r\nRequire: 100rel\r\nContact: <sip:peer@10.9.9.9>\r\n"),
    mk(200, "OK", cseq="3 PRACK"),
    mk(200, "OK", cseq="1 CANCEL", to_tag=None),
    mk(487, "Request Terminated"),
]
tx = MockTx(script4)
drv = sip_call.CallDriver(Cfg(), tx, REG200, log=lambda *a: None)
res = drv.place_call("+15559990000", preconditions="auto", cancel_after_ring=True)
ok(res["policy"] == "simple-alerting", "auto detected simple-alerting: %s" % res["policy"])
ok(len([m for m in tx.out if m.startswith("INVITE ")]) == 1, "only one INVITE (no needless retry)")

print("== Telstra mode: TCP + IPv6 + IPsec sec-agree (template: Android's INVITE to 101, 2026-12-04) ==")
class TelstraCfg(Cfg):
    local_ip = "2001:8004:1915:413:944:f2e6:1dff:5e0c"; local_port = 7901
    transport = "TCP"; instance = "urn:gsma:imei:00000000-000000-0"
    route_preload = "<sip:[2001:8006:3521:4202:7:e1c0:0:12]:10100;lr>"
    extra_headers = ["Require: sec-agree", "Proxy-Require: sec-agree", "Security-Verify: ipsec-3gpp;x"]
telstra_reg200 = ("SIP/2.0 200 OK\r\nP-Associated-URI: <sip:+61400000000@connect.telstra.com>\r\n"
                  "Service-Route: <sip:[2001:8006:3521:4202:7:E1C0:0:12]:10100;transport=tcp;lr>\r\n\r\n")
drv = sip_call.CallDriver(TelstraCfg(), transport=None, reg_200=telstra_reg200, log=lambda *a: None)
ok(drv._target_uri("101") == "sip:101;phone-context=connect.telstra.com@connect.telstra.com;user=phone",
   "short code dialled like Android (phone-context = home domain)")
d = sip_call.CallDialog(TelstraCfg(), drv.from_aor, drv.contact_user, drv.service_route)
offer = sip_call.build_sdp_offer(TelstraCfg.local_ip, 50010, preconditions=False)
ok("c=IN IP6 2001:8004:1915:413:944:f2e6:1dff:5e0c" in offer, "SDP connection line is IN IP6")
inv = d.build_invite(drv._target_uri("101"), offer, preconditions=False)
ok("Via: SIP/2.0/TCP [2001:8004:1915:413:944:f2e6:1dff:5e0c]:7901;" in inv, "Via TCP + bracketed IPv6")
routes = re.findall(r"^Route: (.*?)\r?$", inv, re.M)
ok(routes == [TelstraCfg.route_preload, "<sip:[2001:8006:3521:4202:7:E1C0:0:12]:10100;transport=tcp;lr>"],
   "Route: P-CSCF protected port, then Service-Route (as Android)")
ok("Security-Verify: ipsec-3gpp;x" in inv and "Proxy-Require: sec-agree" in inv, "INVITE carries sec-agree headers")
ok('+sip.instance="<urn:gsma:imei:00000000-000000-0>"' in inv, "Contact uses the real IMEI instance")
answer_200 = ("SIP/2.0 200 OK\r\nTo: <x>;tag=t1\r\nCSeq: 1 INVITE\r\n"
              "Contact: <sip:sgc_c@[2001:8006:3521:4202:7:e1c0:0:12]:10100;transport=tcp>\r\n"
              "Record-Route: <sip:[2001:8006:3521:4202:7:e1c0:0:12]:10100;transport=tcp;lr>\r\n\r\n")
ack = d.build_ack(answer_200)
ok(ack.startswith("ACK sip:sgc_c@[2001:8006:3521:4202:7:e1c0:0:12]:10100;transport=tcp SIP/2.0")
   and "Security-Verify: ipsec-3gpp;x" in ack, "ACK to the 200's Contact, with sec-agree headers")
bye = d.build_bye()
ok("Security-Verify: ipsec-3gpp;x" in bye and "Via: SIP/2.0/TCP" in bye, "BYE with sec-agree headers over TCP")

print("== SDP answer parse (Telstra's real 200 OK answer to Android's call to 101) ==")
telstra_answer = ("v=0\r\no=- 898173194627046 1926737505 IN IP6 2001:8006:3521:4202:7:E1C0:0:12\r\ns=-\r\n"
                  "c=IN IP6 2001:8004::182:7:e1c0:0:36\r\nt=0 0\r\na=sendrecv\r\n"
                  "m=audio 43564 RTP/AVP 116 111\r\nb=AS:49\r\na=rtpmap:116 AMR-WB/16000\r\n"
                  "a=rtpmap:111 telephone-event/16000\r\na=fmtp:111 0-15\r\n")
ok(sip_call.parse_sdp_media(telstra_answer) == {"ip": "2001:8004::182:7:e1c0:0:36", "port": 43564, "voice_pt": 116,
   "voice_codec": "AMR-WB/16000", "voice_fmtp": "", "dtmf_pt": 111, "dtmf_clock": 16000},
   "remote media endpoint + AMR-WB 116 + DTMF 111 at 16 kHz")

print("== media hooks: connected after ACK, ended after BYE completes ==")
hook_log = []
tx = MockTx([mk(100, "Trying", to_tag=None),
             mk(200, "OK", cseq="1 INVITE", extra="Contact: <sip:peer@10.9.9.9>\r\n"),
             mk(200, "OK", cseq="2 BYE")])
drv = sip_call.CallDriver(Cfg(), tx, REG200, log=lambda *a: None,
                          on_connected=lambda resp: hook_log.append(("connected", tx.out[-1].split(" ")[0])),
                          on_ended=lambda: hook_log.append(("ended", tx.out[-1].split(" ")[0])))
drv.place_call("+15559990000", preconditions=False, cancel_after_ring=False, full_connect=True, talk_seconds=0)
ok(hook_log == [("connected", "ACK"), ("ended", "BYE")], "hook order %s" % hook_log)

print("== AMR-NB-only offer (uplink test: this PC only has an AMR-NB encoder) ==")
nb_offer = sip_call.build_sdp_offer("2001:db8::1", 50000, preconditions=False, codecs="amr-nb")
ok("m=audio 50000 RTP/AVP 102 101" in nb_offer and "AMR-WB" not in nb_offer and "a=rtpmap:102 AMR/8000/1" in nb_offer,
   "offer has AMR-NB 102 + DTMF 101 only")

print("\n%d/%d passed" % (N[1], N[0]))
sys.exit(0 if N[1] == N[0] else 1)
