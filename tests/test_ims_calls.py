#!/usr/bin/env python3
"""Offline checks for the event-driven calls (ims_calls) and the D-Bus Voice/Messaging objects
(mmbridge.voice / mmbridge.messaging): SIP sent at each step, states reported, objects published.
No device, no bus."""
import sys
sys.path.insert(0, ".")
import sip, ims_calls
from ims_calls import DIALING, RINGING_OUT, RINGING_IN, ACTIVE, TERMINATED
from sip_fixtures import invite, request, Cfg as UasCfg

passed = failed = 0
def check(name, cond, detail=""):
    global passed, failed
    if cond: passed += 1; print("  PASS", name)
    else: failed += 1; print("  FAIL", name, detail)

class Cfg(UasCfg):
    impi = "001010123456789@ims.mnc001.mcc505.3gppnetwork.org"
    transport = "TCP"
    extra_headers = ["Security-Verify: ipsec-3gpp;alg=hmac-sha-1-96"]
    route_preload = "<sip:[2001:db8::2]:10100;lr>"
    offer_codecs = "all"

class Media:
    def __init__(self):
        self.events, self.remote_sdp = [], None
    def connected(self, remote_sdp):
        self.events.append("start")
        self.remote_sdp = remote_sdp
    def ended(self):
        self.events.append("stop")

REG_200 = "SIP/2.0 200 OK\r\nP-Associated-URI: <sip:+61400000001@connect.telstra.com>\r\n" \
          "Service-Route: <sip:scscf.example;lr>\r\n\r\n"

def response(code, reason, req, to_tag="callee", extra=""):
    return ("SIP/2.0 %d %s\r\nVia: x\r\nFrom: %s\r\nTo: %s;tag=%s\r\nCall-ID: %s\r\nCSeq: %s\r\n"
            "Contact: <sip:+61400000002@[2001:db8::9]:5060>\r\n%sContent-Length: 0\r\n\r\n"
            % (code, reason, sip._hdr(req, "From"), sip._hdr(req, "To"), to_tag, sip._hdr(req, "Call-ID"),
               sip._hdr(req, "CSeq"), extra))

def first_line(msg):
    return msg.split("\r\n", 1)[0]

print("== outgoing call: INVITE -> 180 -> 200 -> peer BYE ==")
sent, states, media = [], [], Media()
mo = ims_calls.MoCall(Cfg(), sent.append, REG_200, "101", None,
                      lambda c, old, new, reason: states.append(new), media, 50000)
mo.start()
inv = sent[-1]
check("INVITE sent to the short code in the home domain", first_line(inv).startswith("INVITE sip:101;phone-context="), first_line(inv))
check("simple alerting: no Require: precondition (Telstra policy)", "Require: precondition" not in inv)
mo.on_response(response(180, "Ringing", inv))
mo.on_response(response(200, "OK", inv))
check("ACK sent after 200", first_line(sent[-1]).startswith("ACK "), first_line(sent[-1]))
check("states DIALING -> RINGING_OUT -> ACTIVE", states == [DIALING, RINGING_OUT, ACTIVE], states)
check("media started on connect", media.events == ["start"])
bye = request("BYE", 2, "callee").replace("Call-ID: mt-1", "Call-ID: " + mo.call_id)
mo.on_request(bye)
check("peer BYE answered 200, call TERMINATED, media stopped",
      first_line(sent[-1]) == "SIP/2.0 200 OK" and states[-1] == TERMINATED and media.events == ["start", "stop"],
      (first_line(sent[-1]), states, media.events))

print("== outgoing call whose SDP answer comes in a reliable 183 (live Telstra, 2026-12-04) ==")
FAR_END_SDP = ("v=0\r\no=- 1 1 IN IP6 2001:db8::77\r\ns=-\r\nc=IN IP6 2001:db8::77\r\nt=0 0\r\n"
               "m=audio 40000 RTP/AVP 104 101\r\na=rtpmap:104 AMR-WB/16000/1\r\na=rtpmap:101 telephone-event/16000\r\n")
sent, states, media = [], [], Media()
mo = ims_calls.MoCall(Cfg(), sent.append, REG_200, "+61400000003", None,
                      lambda c, old, new, reason: states.append(new), media, 50010)
mo.start()
inv = sent[-1]
session_progress = response(183, "Session Progress", inv, extra="Require: 100rel\r\nRSeq: 1\r\nContent-Type: application/sdp\r\n")
session_progress = session_progress.replace("Content-Length: 0\r\n\r\n", "Content-Length: %d\r\n\r\n%s" % (len(FAR_END_SDP), FAR_END_SDP))
mo.on_response(session_progress)
mo.on_response(response(200, "OK", inv))                       # 200 without a body
check("media starts with the 183's SDP when the 200 has none",
      media.events == ["start"] and media.remote_sdp == FAR_END_SDP, media.remote_sdp)

print("== outgoing call hung up while ringing sends CANCEL ==")
sent, states = [], []
mo = ims_calls.MoCall(Cfg(), sent.append, REG_200, "+61400000002", None,
                      lambda c, old, new, reason: states.append(new), Media(), 50002)
mo.start()
mo.on_response(response(180, "Ringing", sent[-1]))
mo.hangup()
check("CANCEL sent, TERMINATED", first_line(sent[-1]).startswith("CANCEL ") and states[-1] == TERMINATED, (first_line(sent[-1]), states))

print("== incoming call: ring, accept, our BYE ==")
sent, states, media = [], [], Media()
mt = ims_calls.MtCall(Cfg(), sent.append, invite(), lambda c, old, new, reason: states.append(new), media, 50004)
check("caller number from From", mt.number == "+61400000000", mt.number)
mt.start()
check("100 Trying + 180 Ringing, RINGING_IN", [first_line(m) for m in sent] == ["SIP/2.0 100 Trying", "SIP/2.0 180 Ringing"]
      and states == [RINGING_IN], ([first_line(m) for m in sent], states))
mt.accept()
check("200 OK with an SDP answer, ACTIVE, media started",
      first_line(sent[-1]) == "SIP/2.0 200 OK" and "m=audio 50004" in sent[-1] and states[-1] == ACTIVE and media.events == ["start"],
      (first_line(sent[-1]), states))
mt.hangup()
bye = sent[-1]
check("our BYE goes to the caller's Contact via the Record-Route",
      first_line(bye).startswith("BYE ") and "Route: <sip:[2001:db8::2]:10100;transport=tcp;lr>" in bye, bye)
check("BYE From carries our to-tag, To carries the caller's tag",
      ";tag=%s" % mt.answerer.to_tag in sip._hdr(bye, "From") and "tag=caller" in sip._hdr(bye, "To"),
      (sip._hdr(bye, "From"), sip._hdr(bye, "To")))
check("TERMINATED after our hangup", states[-1] == TERMINATED)

print("== incoming call offering EVS first (live Telstra caller, 2026-12-04) ==")
EVS_FIRST_OFFER = ("v=0\r\no=- 1 1 IN IP6 2001:db8::88\r\ns=-\r\nc=IN IP6 2001:db8::88\r\nt=0 0\r\n"
                   "m=audio 32424 RTP/AVP 112 104 101\r\na=rtpmap:112 EVS/16000\r\n"
                   "a=rtpmap:104 AMR-WB/16000/1\r\na=rtpmap:101 telephone-event/16000\r\n")
sent, states, media = [], [], Media()
mt = ims_calls.MtCall(Cfg(), sent.append, invite(EVS_FIRST_OFFER), lambda c, old, new, reason: states.append(new), media, 50012)
mt.start(); mt.accept()
import sip_call
remote = sip_call.parse_sdp_media(media.remote_sdp or "")
check("the engine is set up for the AMR-WB our answer chose, not the offer's first codec (EVS)",
      remote and remote["voice_codec"].startswith("AMR-WB") and remote["voice_pt"] == 104, remote)
check("toward the caller's address and port from the offer",
      remote and remote["ip"] == "2001:db8::88" and remote["port"] == 32424, remote)

print("== incoming call declined / cancelled ==")
sent, states = [], []
mt = ims_calls.MtCall(Cfg(), sent.append, invite(), lambda c, old, new, reason: states.append(new), Media(), 50006)
mt.start(); mt.hangup()
check("decline while ringing -> 603", first_line(sent[-1]) == "SIP/2.0 603 Decline", first_line(sent[-1]))
sent, states = [], []
mt = ims_calls.MtCall(Cfg(), sent.append, invite(), lambda c, old, new, reason: states.append(new), Media(), 50008)
mt.start(); mt.on_request(request("CANCEL", 1))
check("caller CANCEL -> 200 + 487, TERMINATED", "SIP/2.0 487 Request Terminated" in [first_line(m) for m in sent]
      and states[-1] == TERMINATED, [first_line(m) for m in sent])

print("== D-Bus Voice / Messaging objects ==")
from mmbridge import mm_enums as mm
from mmbridge.voice import Voice
from mmbridge.messaging import Messaging

class FakeExporter:
    def __init__(self):
        self.objects, self.signals = {}, []
    def export(self, path, iface):
        self.objects.setdefault(path, {})[iface.info.name] = iface
    def unexport(self, path):
        self.objects.pop(path, None)
    def update(self, path, name, props):
        self.objects[path][name].update(props)
    def emit(self, path, name, signal, sig, values):
        self.signals.append((signal, values))

class FakeAgent:
    def __init__(self):
        self.commands = []
    def dial(self, key, number): self.commands.append(("dial", key, number))
    def accept(self, key): self.commands.append(("accept", key))
    def hangup(self, key): self.commands.append(("hangup", key))
    def send_sms(self, key, number, text): self.commands.append(("sms", key, number, text))

ex, agent = FakeExporter(), FakeAgent()
ex.objects[mm.MODEM_PATH] = {}
voice = Voice(ex, agent)
path = voice.create_call({"number": "101"}).unpack()[0]
check("CreateCall -> Call object, CallAdded, Calls lists it",
      path in ex.objects and ("CallAdded", (path,)) in ex.signals and ex.objects[mm.MODEM_PATH][mm.IF_VOICE].values["Calls"] == [path])
ex.objects[path][mm.IF_CALL].methods["Start"]()
check("Call.Start dials through the agent", agent.commands[-1] == ("dial", path, "101"), agent.commands)
ex.objects[path][mm.IF_CALL].methods["Start"]()          # Plasma's modem-daemon Starts it too
check("a second Start on the same call dials nothing more",
      [c for c in agent.commands if c[0] == "dial"] == [("dial", path, "101")], agent.commands)
voice.on_state(path, 0, DIALING, 1)
check("agent state -> Call.State + StateChanged", ex.objects[path][mm.IF_CALL].values["State"] == DIALING
      and ("StateChanged", (0, DIALING, 1)) in ex.signals)
voice.on_incoming("mt-1", "+61400000000")
incoming = [p for p in ex.objects if p.startswith(mm.CALL_PATH_PREFIX) and p != path][0]
check("incoming call -> INCOMING Call object with the number",
      ex.objects[incoming][mm.IF_CALL].values["Direction"] == mm.CALL_DIRECTION_INCOMING and
      ex.objects[incoming][mm.IF_CALL].values["Number"] == "+61400000000")
ex.objects[incoming][mm.IF_CALL].methods["Accept"]()
check("Call.Accept accepts through the agent", agent.commands[-1] == ("accept", "mt-1"))

messaging = Messaging(ex, agent)
received_before = len(messaging.messages)
messaging.on_received({"sender": "+61400000000", "text": "hello"})
sms_path = messaging.messages[-1]
check("received SMS -> Sms object RECEIVED/DELIVER, Added(path, true)",
      ex.objects[sms_path][mm.IF_SMS].values["State"] == mm.SMS_STATE_RECEIVED and
      ex.objects[sms_path][mm.IF_SMS].values["Text"] == "hello" and ("Added", (sms_path, True)) in ex.signals)
out = messaging.create({"number": "+61400000000", "text": "hi"}).unpack()[0]
class Invocation:
    result = None
    def return_value(self, v): self.result = "ok"
    def return_dbus_error(self, name, msg): self.result = name
inv = Invocation()
messaging.send(inv, out)
check("Sms.Send -> SENDING and an agent send", ex.objects[out][mm.IF_SMS].values["State"] == mm.SMS_STATE_SENDING
      and agent.commands[-1] == ("sms", out, "+61400000000", "hi"))
check("Send's D-Bus reply waits for the submit report", inv.result is None)
messaging.on_sent(out, True)
check("report ok -> SENT and Send returns", ex.objects[out][mm.IF_SMS].values["State"] == mm.SMS_STATE_SENT and inv.result == "ok")

print("== registration retry schedule ==")
from ims_agent import next_retry_s, RETRY_MIN_S, RETRY_MAX_S
WORKING_REGISTRATION_S = 0          # the agent's retry delay while a registration is up
delays, d = [], WORKING_REGISTRATION_S
for _ in range(7):
    d = next_retry_s(d)
    delays.append(d)
check("a dropped working registration is retried at once, then 20 s doubling to the 300 s cap",
      [WORKING_REGISTRATION_S] + delays == [0, 20, 40, 80, 160, 300, 300, 300], [WORKING_REGISTRATION_S] + delays)

print("\n%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
