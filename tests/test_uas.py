#!/usr/bin/env python3
"""Offline checks for the terminating side (sip_uas.CallAnswerer), SDP answers and
multi-Via responses. No device."""
import re, sys
sys.path.insert(0, ".")
import sip, sip_call
from sip_uas import CallAnswerer
from sip_fixtures import ANDROID_OFFER, Cfg, invite, request

passed = failed = 0
def check(name, cond, detail=""):
    global passed, failed
    if cond: passed += 1; print("  PASS", name)
    else: failed += 1; print("  FAIL", name, detail)



def status(msg): return int(msg.split(" ", 2)[1])
def to_tags(msgs): return {re.search(r"^To: .*;tag=(\S+)", m, re.M).group(1) for m in msgs if status(m) != 100}

print("== responses echo every Via in order ==")
resp = sip.build_response(invite(), 180, "Ringing", to_tag="abc")
check("both Vias, in order", re.findall(r"^Via: .*branch=(\S+)", resp, re.M) == ["z9hG4bKpcscf", "z9hG4bKscscf"],
      re.findall(r"^Via: .*", resp, re.M))
check("given To tag used", "To: <sip:+61400000000@connect.telstra.com>;tag=abc" in resp)

print("== SDP answer to Android's real offer ==")
answer = sip_call.build_sdp_answer(ANDROID_OFFER, "2001:db8::1", 50000)
check("picks AMR-WB 116 + 16 kHz telephone-event 111 (skips EVS)", "m=audio 50000 RTP/AVP 116 111" in answer, answer)
check("answer is IN IP6 on our address", "c=IN IP6 2001:db8::1" in answer)
check("no AMR in the offer -> no answer", sip_call.build_sdp_answer("m=audio 1 RTP/AVP 0\r\na=rtpmap:0 PCMU/8000\r\n", "::1", 1) is None)

print("== ring, then caller cancels ==")
sent = []
mt = CallAnswerer(Cfg(), sent.append, answer=False, log=lambda *a: None)
mt.on_request(invite())
check("100 then 180", [status(m) for m in sent] == [100, 180], [status(m) for m in sent])
check("180 has Contact + copied Record-Route",
      "Contact: <sip:001010123456789@[2001:db8::1]:7901>" in sent[1] and "Record-Route: <sip:[2001:db8::2]:10100;transport=tcp;lr>" in sent[1])
mt.on_request(request("CANCEL", 1))
check("CANCEL -> 200 (CANCEL) + 487 (INVITE)",
      [(status(m), sip._hdr(m, "CSeq")) for m in sent[2:]] == [(200, "1 CANCEL"), (487, "1 INVITE")])
check("one To tag for the whole dialog", len(to_tags(sent)) == 1, to_tags(sent))

print("== answer, ACK, then BYE ==")
sent.clear()
mt = CallAnswerer(Cfg(), sent.append, answer=True, rtp_port=50000, log=lambda *a: None)
mt.on_request(invite())
check("100, 180, 200", [status(m) for m in sent] == [100, 180, 200])
answered_sdp = []
CallAnswerer(Cfg(), lambda m: None, answer=True, rtp_port=50002, log=lambda *a: None,
             on_answered=answered_sdp.append).on_request(invite())
check("on_answered gets our SDP answer (own port 50002)", answered_sdp and "m=audio 50002 RTP/AVP 116 111" in answered_sdp[0])
check("200 carries the SDP answer", "m=audio 50000 RTP/AVP 116 111" in sent[2] and "Content-Type: application/sdp" in sent[2])
mt.on_request(request("ACK", 1, mt.to_tag)); mt.on_request(request("BYE", 2, mt.to_tag))
check("ACK silent, BYE -> 200", [status(m) for m in sent[3:]] == [200] and mt.state == "ended")
sent.clear()
CallAnswerer(Cfg(), sent.append, answer=True, log=lambda *a: None).on_request(invite("m=audio 1 RTP/AVP 0\r\n"))
check("offer without AMR -> 488", status(sent[-1]) == 488)

print("== driver: peer hangs up first -> we do not send our own BYE ==")
class MockTx:
    def __init__(self, script): self.script, self.out = list(script), []
    def send(self, m): self.out.append(m)
    def recv(self, t): return self.script.pop(0) if self.script else None
class DriverCfg(Cfg):
    home = "ims.mnc001.mcc505.3gppnetwork.org"
dialog = sip_call.CallDialog(DriverCfg(), "sip:+61400000000@connect.telstra.com", "u", None)
peer_bye = request("BYE", 2, "x").replace("Call-ID: mt-1", "Call-ID: " + dialog.call_id)
tx = MockTx([peer_bye])
driver = sip_call.CallDriver(DriverCfg(), tx, "", log=lambda *a: None)
outcome = driver._hold_and_hang_up(dialog, 1)
check("reported as peer hang-up", outcome == "peer-bye", outcome)
check("peer BYE answered 200, no BYE of ours", [m.split(" ", 2)[:2] for m in tx.out] == [["SIP/2.0", "200"]], tx.out)

print("\n%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
