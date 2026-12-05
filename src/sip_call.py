#!/usr/bin/env python3
"""SIP MMTel call control (3GPP VoLTE MO call) on top of the registered dialog.

Builds on sip.py / volte_login.py: reuses the registered IMPU/AOR, the Service-Route
learned at REGISTER, and the same transport bound to the IMS bearer. Implements the
originating-UE call state machine (TS 24.229 / RFC 3261 + 3262 100rel + 3312 preconditions):

  INVITE  (SDP offer: AMR-WB/AMR/PCMA/PCMU + telephone-event, preconditions not-yet-met)
    -> 100 Trying
    -> 183 Session Progress (SDP answer, Require:100rel, RSeq)   -> PRACK
    -> [network sets up the dedicated QCI-1 voice bearer]
    -> UPDATE (preconditions now met: a=curr:qos local sendrecv)  -> 200
    -> 180 Ringing  (PRACK if reliable)
    -> 200 OK        -> ACK          (call connected)
    ...  BYE / CANCEL to tear down.

What is provable from Arch userspace today: the whole SIGNALING path above (it rides the
IMS bearer we already drive for REGISTER). The RTP media itself needs the dedicated voice
bearer in the kernel rmnet/QMAP data plane (netd's today, ours on Linux-only) - exactly the
same wall as mobile data. So the live runner drives the call to 18x and CANCELs before
connect: proves the IMS core accepts and progresses our natively-built call, no media needed.
"""
import re, random, socket, time
import sip


# ---------- SDP ----------

def _ip_version(ip):
    return "IP6" if ":" in ip else "IP4"

AMR_NB_ONLY_MEDIA = ["m=audio %d RTP/AVP 102 101", "b=AS:30", "b=RS:0", "b=RR:0",
                     "a=rtpmap:102 AMR/8000/1", "a=fmtp:102 mode-change-capability=2; max-red=0",
                     "a=rtpmap:101 telephone-event/8000", "a=fmtp:101 0-15"]

def build_sdp_offer(local_ip, rtp_port, preconditions=True, codecs="all"):
    """3GPP MMTel voice offer. AMR-WB (104/105), AMR-NB (102), G722/PCMA/PCMU fallbacks,
    telephone-event (DTMF). With preconditions the local QoS starts 'none' (bearer not up)
    so the network sets up the dedicated bearer before alerting. codecs="amr-nb" offers AMR-NB only."""
    sid = random.randint(100000000, 999999999)
    L = [
        "v=0",
        "o=- %d %d IN %s %s" % (sid, sid, _ip_version(local_ip), local_ip),
        "s=-",
        "c=IN %s %s" % (_ip_version(local_ip), local_ip),
        "t=0 0",
    ]
    if codecs == "amr-nb":
        L += [AMR_NB_ONLY_MEDIA[0] % rtp_port] + AMR_NB_ONLY_MEDIA[1:]
    else:
        L += [
            "m=audio %d RTP/AVP 104 105 102 9 8 0 100 101" % rtp_port,
            "b=AS:49",
            "b=RS:0",
            "b=RR:0",
            "a=rtpmap:104 AMR-WB/16000/1",
            "a=fmtp:104 mode-change-capability=2; max-red=0",
            "a=rtpmap:105 AMR-WB/16000/1",
            "a=fmtp:105 octet-align=1; mode-change-capability=2; max-red=0",
            "a=rtpmap:102 AMR/8000/1",
            "a=fmtp:102 mode-change-capability=2; max-red=0",
            "a=rtpmap:9 G722/8000",
            "a=rtpmap:8 PCMA/8000",
            "a=rtpmap:0 PCMU/8000",
            "a=rtpmap:100 telephone-event/16000",        # DTMF at the AMR-WB clock (as Android offers)
            "a=fmtp:100 0-15",
            "a=rtpmap:101 telephone-event/8000",
            "a=fmtp:101 0-15",
        ]
    L += [
        "a=ptime:20",
        "a=maxptime:240",
        "a=sendrecv",
    ]
    if preconditions:
        L += [
            "a=curr:qos local none",
            "a=curr:qos remote none",
            "a=des:qos mandatory local sendrecv",
            "a=des:qos mandatory remote sendrecv",
            "a=conf:qos remote sendrecv",
        ]
    return "\r\n".join(L) + "\r\n"


def build_sdp_answer(offer, local_ip, rtp_port):
    """Answer an audio offer with its first AMR-WB/AMR payload type (+ matching telephone-event).
    None when the offer has no codec we take."""
    rtpmaps = dict(re.findall(r"a=rtpmap:(\d+) ([^\r\n]+)", offer))
    fmtps = dict(re.findall(r"a=fmtp:(\d+) ([^\r\n]+)", offer))
    m = re.search(r"m=audio \d+ RTP/AVP ([\d ]+)", offer)
    offered = m.group(1).split() if m else []
    voice = next((pt for pt in offered if rtpmaps.get(pt, "").upper().startswith(("AMR-WB/", "AMR/"))), None)
    if voice is None:
        return None
    clock = rtpmaps[voice].split("/")[1]
    dtmf = next((pt for pt in offered if rtpmaps.get(pt, "") == "telephone-event/" + clock), None)
    chosen = [voice] + ([dtmf] if dtmf else [])
    sid = random.randint(100000000, 999999999)
    lines = ["v=0", "o=- %d %d IN %s %s" % (sid, sid, _ip_version(local_ip), local_ip), "s=-",
             "c=IN %s %s" % (_ip_version(local_ip), local_ip), "t=0 0",
             "m=audio %d RTP/AVP %s" % (rtp_port, " ".join(chosen))]
    for pt in chosen:
        lines.append("a=rtpmap:%s %s" % (pt, rtpmaps[pt]))
        if pt in fmtps:
            lines.append("a=fmtp:%s %s" % (pt, fmtps[pt]))
    lines += ["a=ptime:20", "a=sendrecv"]
    return "\r\n".join(lines) + "\r\n"


def sdp_body(message_text):
    """The body (SDP) of a SIP message, or ""."""
    return message_text.split("\r\n\r\n", 1)[1] if "\r\n\r\n" in message_text else ""


def answered_media(offer, answer):
    """The far end's media for a call we answered: its address and port (from the offer) with the
    codecs our answer chose. The offer alone may list a codec first that we refused (EVS)."""
    conn = re.search(r"c=IN IP[46] \S+", offer)
    port = re.search(r"m=audio (\d+)", offer)
    if not conn or not port:
        return None
    sdp = re.sub(r"c=IN IP[46] \S+", conn.group(0), answer, count=1)
    return re.sub(r"m=audio \d+", "m=audio " + port.group(1), sdp, count=1)


def parse_sdp_media(sdp):
    """Remote audio endpoint + payload types from an SDP answer -> dict, or None."""
    conn = re.search(r"c=IN IP[46] (\S+)", sdp)
    media = re.search(r"m=audio (\d+) RTP/AVP ([\d ]+)", sdp)
    if not conn or not media:
        return None
    rtpmaps = dict(re.findall(r"a=rtpmap:(\d+) ([^\r\n]+)", sdp))
    pts = media.group(2).split()
    voice = next((pt for pt in pts if not rtpmaps.get(pt, "").startswith("telephone-event")), None)
    events = [pt for pt in pts if rtpmaps.get(pt, "").startswith("telephone-event")]
    voice_clock = (rtpmaps.get(voice, "").split("/") + ["", ""])[1]
    # RFC 4733: the telephone-event at the voice codec's clock rate, else the first one offered
    dtmf = next((pt for pt in events if rtpmaps[pt].split("/")[1] == voice_clock), events[0] if events else None)
    fmtps = dict(re.findall(r"a=fmtp:(\d+) ([^\r\n]+)", sdp))
    return {"ip": conn.group(1), "port": int(media.group(1)),
            "voice_pt": int(voice) if voice else None, "voice_codec": rtpmaps.get(voice, ""),
            "voice_fmtp": fmtps.get(voice, ""), "dtmf_pt": int(dtmf) if dtmf else None,
            "dtmf_clock": int(rtpmaps[dtmf].split("/")[1]) if dtmf else None}


def sdp_preconditions_met(local_ip, rtp_port):
    """SDP for the UPDATE sent once our side's bearer/QoS is up: local curr -> sendrecv."""
    sid = random.randint(100000000, 999999999)
    return "\r\n".join([
        "v=0",
        "o=- %d %d IN %s %s" % (sid, sid, _ip_version(local_ip), local_ip),
        "s=-",
        "c=IN %s %s" % (_ip_version(local_ip), local_ip),
        "t=0 0",
        "m=audio %d RTP/AVP 104 105 102 9 8 0 101" % rtp_port,
        "a=curr:qos local sendrecv",
        "a=curr:qos remote none",
        "a=des:qos mandatory local sendrecv",
        "a=des:qos mandatory remote sendrecv",
        "a=sendrecv",
    ]) + "\r\n"


# ---------- header helpers ----------

MMTEL_ICSI = "urn%3Aurn-7%3A3gpp-service.ims.icsi.mmtel"

def _token(n=12):
    return "".join(random.choice("0123456789abcdef") for _ in range(n))

_all_hdr = sip._all_hdr

def to_tag(resp_text):
    v = sip._hdr(resp_text, "To") or ""
    m = re.search(r"tag=([^;>\s]+)", v)
    return m.group(1) if m else None

def record_route_set(resp_text):
    """Route set for in-dialog requests = Record-Route reversed (RFC 3261 s12.1.2)."""
    rrs = []
    for v in _all_hdr(resp_text, "Record-Route"):
        rrs += [x.strip() for x in v.split(",") if x.strip()]
    return list(reversed(rrs))

def remote_target(resp_text):
    """The peer's Contact URI (dialog remote target) from a 2xx/18x."""
    v = sip._hdr(resp_text, "Contact") or ""
    m = re.search(r"<([^>]+)>", v)
    return m.group(1) if m else (v.split(";")[0].strip() or None)

def rseq(resp_text):
    v = sip._hdr(resp_text, "RSeq")
    return int(v) if v and v.isdigit() else None

def cseq_num(text):
    v = sip._hdr(text, "CSeq") or ""
    m = re.match(r"\s*(\d+)", v)
    return int(m.group(1)) if m else None

def requires(resp_text, token):
    for v in _all_hdr(resp_text, "Require"):
        if token.lower() in v.lower():
            return True
    return False

def classify_precondition_policy(code, msg):
    """What a response to a PLAIN (no-precondition) INVITE tells us about carrier policy.
    -> 'demands' (carrier requires preconditions), 'unsupported' (carrier can't do them,
    simple only), or None (not a precondition signal)."""
    if code == 421:                       # Extension Required: server names what it needs
        req = " ".join(_all_hdr(msg, "Require")).lower()
        return "demands" if "precondition" in req else None
    if code == 420:                       # Bad Extension: server lists what it can't do
        uns = " ".join(_all_hdr(msg, "Unsupported")).lower()
        return "unsupported" if "precondition" in uns else None
    if code == 580:                       # Precondition Failure (RFC 3312)
        return "demands"
    if code == 488:                       # Not Acceptable Here - sometimes a qos/precondition hint
        w = (sip._hdr(msg, "Warning") or "").lower()
        return "demands" if ("precondition" in w or "qos" in w) else None
    return None


# ---------- request builders ----------

class CallDialog:
    """Originating INVITE dialog state."""
    def __init__(self, cfg, from_aor, contact_user, route_service):
        self.cfg = cfg
        self.from_aor = from_aor                 # our registered public id (tel:/sip:)
        self.contact_user = contact_user
        self.call_id = _token(16) + "@" + cfg.local_ip
        self.from_tag = _token(8)
        self.to_tag = None                       # learned from first dialog-establishing response
        self.cseq = 0
        self.invite_cseq = None
        self.invite_branch = None
        self.invite_via = None
        self.route_service = route_service       # Service-Route (originating), pre-loaded route
        self.route_set = None                    # Record-Route reversed, once known
        self.remote_target = None
        self.rtp_port = 50000 + random.randint(0, 4000) * 2

    def learn_dialog(self, resp_text):
        if self.to_tag is None:
            t = to_tag(resp_text)
            if t:
                self.to_tag = t
        rs = record_route_set(resp_text)
        if rs:
            self.route_set = rs
        rt = remote_target(resp_text)
        if rt:
            self.remote_target = rt

    def _routes(self):
        if self.route_set:
            return self.route_set
        return [r for r in (getattr(self.cfg, "route_preload", None), self.route_service) if r]

    def _extra(self):
        """Headers every request carries on this registration (sec-agree, Security-Verify)."""
        return list(getattr(self.cfg, "extra_headers", []))

    def _transport(self):
        return getattr(self.cfg, "transport", "UDP")

    def _contact(self):
        instance = getattr(self.cfg, "instance", None) or "urn:gsma:imei:" + _token(15)
        return ('<sip:%s@%s>;+sip.instance="<%s>";+g.3gpp.icsi-ref="%s"'
                % (self.contact_user, sip.hostport(self.cfg.local_ip, self.cfg.local_port),
                   instance, MMTEL_ICSI))

    def build_invite(self, target_uri, sdp, pani=None, preconditions=True):
        self.cseq += 1
        self.invite_cseq = self.cseq
        self._invite_target = target_uri
        self.invite_branch = "z9hG4bK" + _token(12)
        self.invite_via = "SIP/2.0/%s %s;branch=%s;rport" % (
            self._transport(), sip.hostport(self.cfg.local_ip, self.cfg.local_port), self.invite_branch)
        sup = "100rel, timer" + (", precondition" if preconditions else "")
        lines = ["INVITE %s SIP/2.0" % target_uri,
                 "Via: " + self.invite_via,
                 "Max-Forwards: 70"]
        for r in self._routes():
            lines.append("Route: " + (r if r.startswith("<") else "<%s>" % r))
        lines += [
            "From: <%s>;tag=%s" % (self.from_aor, self.from_tag),
            "To: <%s>" % target_uri,
            "Call-ID: " + self.call_id,
            "CSeq: %d INVITE" % self.invite_cseq,
            "Contact: " + self._contact(),
            "Allow: INVITE, ACK, CANCEL, BYE, UPDATE, PRACK, INFO, MESSAGE, REFER, NOTIFY",
            "Supported: " + sup,
            'Accept-Contact: *;+g.3gpp.icsi-ref="%s"' % MMTEL_ICSI,
            'P-Preferred-Identity: <%s>' % self.from_aor,
            'P-Preferred-Service: urn:urn-7:3gpp-service.ims.icsi.mmtel',
            "Session-Expires: 1800",
            "Min-SE: 90",
            "Accept: application/sdp, application/3gpp-ims+xml",
            "P-Early-Media: supported",
        ] + self._extra()
        if pani:
            lines.append("P-Access-Network-Info: " + pani)
        if preconditions:
            lines.append("Require: precondition")
        lines += ["Content-Type: application/sdp",
                  "Content-Length: %d" % len(sdp.encode()), "", ""]
        return "\r\n".join(lines) + sdp

    def _via(self):
        return "SIP/2.0/%s %s;branch=z9hG4bK%s;rport" % (
            self._transport(), sip.hostport(self.cfg.local_ip, self.cfg.local_port), _token(12))

    def _dialog_headers(self, method, target):
        """From/To/Call-ID/CSeq + Route set for an in-dialog request."""
        self.cseq += 1
        lines = ["%s %s SIP/2.0" % (method, target), "Via: " + self._via(), "Max-Forwards: 70"]
        for r in self._routes():
            lines.append("Route: " + (r if r.startswith("<") else "<%s>" % r))
        lines += [
            "From: <%s>;tag=%s" % (self.from_aor, self.from_tag),
            "To: <%s>%s" % (target, (";tag=" + self.to_tag) if self.to_tag else ""),
            "Call-ID: " + self.call_id,
            "CSeq: %d %s" % (self.cseq, method),
        ] + self._extra()
        return lines

    def build_prack(self, resp_text):
        """PRACK a reliable provisional (RFC 3262). RAck = <RSeq> <CSeq-of-provisional> INVITE."""
        tgt = self.remote_target or self.from_aor
        lines = self._dialog_headers("PRACK", tgt)
        rs = rseq(resp_text)
        lines += ["RAck: %d %d INVITE" % (rs or 1, cseq_num(resp_text) or self.invite_cseq),
                  "Contact: " + self._contact(), "Content-Length: 0", "", ""]
        return "\r\n".join(lines)

    def build_update(self, sdp):
        """UPDATE carrying preconditions-met SDP (RFC 3311 + 3312)."""
        tgt = self.remote_target or self.from_aor
        lines = self._dialog_headers("UPDATE", tgt)
        lines += ["Contact: " + self._contact(),
                  "Content-Type: application/sdp",
                  "Content-Length: %d" % len(sdp.encode()), "", ""]
        return "\r\n".join(lines) + sdp

    def build_ack(self, final_resp_text):
        """ACK to a 2xx (own transaction, end-to-end, routed by the dialog route set)."""
        self.learn_dialog(final_resp_text)
        tgt = self.remote_target or self.from_aor
        # ACK uses the INVITE's CSeq number (RFC 3261 s13.2.2.4), method ACK
        lines = ["ACK %s SIP/2.0" % tgt, "Via: " + self._via(), "Max-Forwards: 70"]
        for r in self._routes():
            lines.append("Route: " + (r if r.startswith("<") else "<%s>" % r))
        lines += [
            "From: <%s>;tag=%s" % (self.from_aor, self.from_tag),
            "To: <%s>%s" % (tgt, (";tag=" + self.to_tag) if self.to_tag else ""),
            "Call-ID: " + self.call_id,
            "CSeq: %d ACK" % self.invite_cseq,
        ] + self._extra() + [
            "Content-Length: 0", "", "",
        ]
        return "\r\n".join(lines)

    def build_cancel(self):
        """CANCEL the pending INVITE (same branch/CSeq/To-no-tag as the INVITE, RFC 3261 s9.1)."""
        lines = ["CANCEL %s SIP/2.0" % self._invite_target,
                 "Via: " + self.invite_via,     # MUST match the INVITE's top Via
                 "Max-Forwards: 70"]
        for r in self._routes():
            lines.append("Route: " + (r if r.startswith("<") else "<%s>" % r))
        lines += [
            "From: <%s>;tag=%s" % (self.from_aor, self.from_tag),
            "To: <%s>" % self._invite_target,   # no to-tag on CANCEL
            "Call-ID: " + self.call_id,
            "CSeq: %d CANCEL" % self.invite_cseq,
        ] + self._extra() + [
            "Content-Length: 0", "", "",
        ]
        return "\r\n".join(lines)

    def build_bye(self):
        tgt = self.remote_target or self.from_aor
        lines = self._dialog_headers("BYE", tgt)
        lines += ["Content-Length: 0", "", ""]
        return "\r\n".join(lines)

    def build_ack_nonok(self, resp_text):
        """ACK a non-2xx final to the INVITE (RFC 3261 s17.1.1.3): same Request-URI, same top
        Via/branch as the INVITE, same CSeq number (method ACK), To-tag from the response."""
        tt = to_tag(resp_text)
        lines = ["ACK %s SIP/2.0" % self._invite_target,
                 "Via: " + self.invite_via,
                 "Max-Forwards: 70",
                 "From: <%s>;tag=%s" % (self.from_aor, self.from_tag),
                 "To: <%s>%s" % (self._invite_target, (";tag=" + tt) if tt else ""),
                 "Call-ID: " + self.call_id,
                 "CSeq: %d ACK" % self.invite_cseq] + self._extra() + [
                 "Content-Length: 0", "", ""]
        return "\r\n".join(lines)


# ---------- originating call driver ----------

class CallDriver:
    """Drives a single MO call over the registered transport. Reuses the registered AOR
    (From/P-Preferred-Identity), the Service-Route from REGISTER, and the IMS-bearer socket."""
    def __init__(self, cfg, transport, reg_200, log=print, rtp_sock=None, on_request=None,
                 on_connected=None, on_ended=None):
        self.cfg, self.tx, self.log = cfg, transport, log
        self.on_connected, self.on_ended = on_connected, on_ended   # media hooks (e.g. ims_media)
        self.on_request = on_request           # handler for inbound requests (e.g. sip_uas.CallAnswerer)
        self.reg_200 = reg_200 or ""
        self.rtp_sock = rtp_sock
        user = cfg.impu[4:] if cfg.impu.startswith("sip:") else cfg.impu
        self.from_aor = sip.assoc_sip_uri(self.reg_200) or ("sip:" + user)
        self.contact_user = self.from_aor.split(":", 1)[1].split("@")[0]
        self.service_route = sip._hdr(self.reg_200, "Service-Route")

    def _target_uri(self, dest):
        """Dial string -> request URI. A number -> tel: ... user=phone sip URI in the home domain."""
        if dest.startswith(("sip:", "tel:")):
            return dest
        if dest.startswith("+"):
            return "tel:%s" % dest
        # short code / national number: home-network dialling context (seen live on Telstra)
        domain = self.from_aor.split("@", 1)[1] if "@" in self.from_aor else "invalid"
        return "sip:%s;phone-context=%s@%s;user=phone" % (dest, domain, domain)

    def place_call(self, dest, pani=None, preconditions="auto", cancel_after_ring=True,
                   full_connect=False, talk_seconds=8, overall_timeout=20.0, ring_grace=5.0):
        """Place a call. preconditions: True (full 3GPP), False (plain/simple alerting), or
        'auto' - try plain first and, if the carrier demands preconditions, retry with full.
        The carrier's policy is reported in res['policy'] (discovered, not hardcoded)."""
        order = {"auto": [False, True], True: [True], False: [False]}.get(preconditions, [False, True])
        res = None
        for i, use_pre in enumerate(order):
            if i:
                self.log("  -> carrier demands preconditions; retrying with full 3GPP preconditions")
            res = self._attempt(dest, pani, use_pre, cancel_after_ring, full_connect,
                                talk_seconds, overall_timeout, ring_grace)
            res["precondition_mode"] = "full" if use_pre else "simple"
            if res["progress"] or res["ringing"] or res["answered"]:
                res["policy"] = "mandatory-preconditions" if use_pre else "simple-alerting"
                return res
            if res.get("demanded") == "unsupported":
                res["policy"] = "simple-only (carrier rejects the precondition extension)"
                return res
            if res.get("demanded") == "demands" and not use_pre and len(order) > i + 1:
                continue        # fall through to the full-precondition attempt
            break
        if res is not None and "policy" not in res:
            res["policy"] = ("mandatory-preconditions (needs the QoS bearer; 580/421)"
                             if res.get("demanded") == "demands" else "undetermined")
        return res

    BYE_RESPONSE_SECONDS = 4.0

    def _hold_and_hang_up(self, d, seconds):
        """Hold the connected call, then BYE unless the peer hung up first.
        -> our BYE's final response code, 'peer-bye', or None (no response)."""
        self.log("  holding call %ds ..." % seconds)
        end = time.time() + seconds
        while time.time() < end:
            msg = self.tx.recv(max(0.2, end - time.time()))
            if not msg or msg.startswith("SIP/2.0"):
                continue
            self._inbound(msg)
            if sip.is_method(msg, "BYE") and sip._hdr(msg, "Call-ID") == d.call_id:
                self.log("  peer hung up")
                return "peer-bye"
        self.tx.send(d.build_bye())
        self.log("  -> BYE (hang up)")
        code = self._await_response("BYE")
        self.log("  <- %s to BYE" % (code or "no response"))
        return code

    def _inbound(self, msg):
        """Inbound request: to the handler when given, else a plain 200."""
        if self.on_request:
            self.on_request(msg)
        else:
            self.tx.send(sip.build_response(msg, 200, "OK"))

    def _await_response(self, method):
        """Final response code to our `method` request, answering any request that arrives meanwhile."""
        end = time.time() + self.BYE_RESPONSE_SECONDS
        while time.time() < end:
            msg = self.tx.recv(max(0.2, end - time.time()))
            if not msg:
                continue
            if not msg.startswith("SIP/2.0"):
                self._inbound(msg)
                continue
            code = sip.parse_response(msg)["code"]
            if (sip._hdr(msg, "CSeq") or "").upper().endswith(method) and code and code >= 200:
                return code
        return None

    def _attempt(self, dest, pani=None, preconditions=True, cancel_after_ring=True,
                 full_connect=False, talk_seconds=8, overall_timeout=20.0, ring_grace=5.0):
        tgt = self._target_uri(dest)
        d = CallDialog(self.cfg, self.from_aor, self.contact_user, self.service_route)
        if self.rtp_sock is not None:
            try: d.rtp_port = self.rtp_sock.getsockname()[1]
            except OSError: pass
        sdp = build_sdp_offer(self.cfg.local_ip, d.rtp_port, preconditions=preconditions,
                              codecs=getattr(self.cfg, "offer_codecs", "all"))
        inv = d.build_invite(tgt, sdp, pani=pani, preconditions=preconditions)
        self.log("INVITE -> %s  (RTP %s:%d, preconditions=%s)" % (tgt, self.cfg.local_ip, d.rtp_port, preconditions))
        self.tx.send(inv)

        seen = {"100": False, "progress": False, "ringing": False, "answer": False,
                "prack": 0, "update": 0, "bye": None}
        saw_codes = []
        did_cancel = False
        negotiated = None
        progress_t = None
        demanded = None
        cancel_deadline = None
        end = time.time() + overall_timeout
        while time.time() < end:
            # self-call / voicemail answers with early media (183) and may never send 180;
            # once we've had session progress for ring_grace, tear down - control is proven.
            if (cancel_after_ring and not full_connect and not did_cancel
                    and progress_t is not None and time.time() - progress_t > ring_grace):
                self.tx.send(d.build_cancel()); did_cancel = True; cancel_deadline = time.time() + 4
                self.log("  -> CANCEL (session progress held %.0fs, no 180; tearing down)" % ring_grace)
            if cancel_deadline and time.time() > cancel_deadline:
                break          # gave the 200/487 a bounded window after CANCEL
            # cap per-recv wait so the loop iterates often enough for the grace check to run
            msg = self.tx.recv(min(1.0, max(0.2, end - time.time())))
            if not msg:
                continue
            first = msg.split("\r\n", 1)[0]
            if not msg.startswith("SIP/2.0"):
                # inbound request on the dialog (UPDATE/re-INVITE/BYE/NOTIFY) -> 200
                meth = first.split(" ", 1)[0].upper()
                self.log("  <= %s" % meth)
                self._inbound(msg)
                if meth == "BYE" and sip._hdr(msg, "Call-ID") == d.call_id:
                    self.log("  peer sent BYE -> call ended")
                    break
                continue
            resp = sip.parse_response(msg)
            code, reason = resp["code"], resp["reason"]
            cm = (sip._hdr(msg, "CSeq") or "")
            meth = cm.split()[-1].upper() if cm else "?"
            saw_codes.append("%s(%s)" % (code, meth))
            self.log("  <- %d %s   [CSeq %s]" % (code, reason, cm.strip()))

            if meth != "INVITE":
                # responses to our PRACK / UPDATE / etc. (prack is counted on send, not here)
                if meth == "UPDATE" and code == 200: seen["update"] += 1
                continue

            # ---- responses to the INVITE ----
            if code == 100:
                seen["100"] = True
                continue
            if code == 183 or (180 <= code < 200):
                d.learn_dialog(msg)
                if requires(msg, "100rel") and rseq(msg):
                    self.tx.send(d.build_prack(msg)); seen["prack"] += 1
                    self.log("  -> PRACK (RSeq %s)" % rseq(msg))
                if code == 183:
                    seen["progress"] = True
                    progress_t = time.time()
                    body = msg.split("\r\n\r\n", 1)[1] if "\r\n\r\n" in msg else ""
                    if body.strip():
                        mm = re.search(r"m=audio\s+(\d+)[^\r\n]*", body)
                        rm = re.search(r"a=rtpmap:\d+\s+([^\r\n]+)", body)
                        ca = re.search(r"c=IN IP[46]\s+(\S+)", body)
                        negotiated = "%s @ %s:%s" % (rm.group(1) if rm else "?",
                                                     ca.group(1) if ca else "?",
                                                     mm.group(1) if mm else "?")
                        self.log("  183 Session Progress - SDP answer, media negotiated: %s" % negotiated)
                    if preconditions:
                        self.tx.send(d.build_update(sdp_preconditions_met(self.cfg.local_ip, d.rtp_port)))
                        self.log("  -> UPDATE (preconditions met, local sendrecv)")
                elif 180 <= code <= 182:
                    seen["ringing"] = True
                    self.log("  *** 180 Ringing - callee is ALERTING; our native INVITE reached the far end ***")
                    if cancel_after_ring and not full_connect and not did_cancel:
                        self.tx.send(d.build_cancel()); did_cancel = True; cancel_deadline = time.time() + 4
                        self.log("  -> CANCEL (tearing down before connect; no billable call)")
                continue
            if 200 <= code < 300:
                seen["answer"] = True
                self.tx.send(d.build_ack(msg))
                self.log("  -> ACK   *** CALL CONNECTED ***")
                if self.on_connected:
                    self.on_connected(msg)
                if full_connect:
                    seen["bye"] = self._hold_and_hang_up(d, talk_seconds)
                if self.on_ended:
                    self.on_ended()
                break
            if code >= 300:
                # final failure (incl. 487 after our CANCEL) -> ACK it
                self.tx.send(d.build_ack_nonok(msg))
                pol = classify_precondition_policy(code, msg)
                if pol:
                    demanded = pol
                    self.log("  %d => carrier precondition policy: %s" % (code, pol))
                if code == 487 and did_cancel:
                    self.log("  487 Request Terminated (our CANCEL took) -> ACK. Teardown clean.")
                elif not pol:
                    self.log("  final %d -> ACK" % code)
                break

        return {"codes": saw_codes, "trying": seen["100"], "progress": seen["progress"],
                "ringing": seen["ringing"], "answered": seen["answer"], "negotiated": negotiated,
                "pracks": seen["prack"], "updates": seen["update"], "cancelled": did_cancel,
                "demanded": demanded, "bye_response": seen["bye"]}
