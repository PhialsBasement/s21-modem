"""Event-driven VoLTE calls for a long-running IMS agent: one MO or MT call at a time, driven by
incoming SIP messages and by user commands (dial / accept / hang up). Builds on the proven
CallDialog (originating requests) and CallAnswerer (terminating responses)."""
import socket, sys, time
import sip, sip_call
from sip_uas import CallAnswerer

RTP_PORTS = range(50000, 50040, 2)      # must match the 60_ims.nft firewall range
TELSTRA_PRECONDITIONS = False           # carrier policy found live: simple alerting, no preconditions

# call states (same values as ModemManager's MMCallState)
DIALING, RINGING_OUT, RINGING_IN, ACTIVE, TERMINATED = 1, 2, 3, 4, 7
# end reasons (MMCallStateReason)
REASON_OUTGOING_STARTED, REASON_INCOMING_NEW, REASON_ACCEPTED = 1, 2, 3
REASON_TERMINATED, REASON_REFUSED_OR_BUSY, REASON_ERROR = 4, 5, 6

# Longest a call may stay in a setup state with nothing happening before it is given up. Without
# this a lost final response / CANCEL leaves the agent's one call slot taken for good: every later
# INVITE gets 486 Busy, every dial is refused and re-registration is put off, all silently.
# 32 s = SIP Timer B (64*T1): no answer at all to our INVITE. Ringing allows longer than any
# network's own no-answer timer (they normally end the call themselves with 480/487).
STATE_TIMEOUT_S = {0: 32, DIALING: 32, RINGING_OUT: 180, RINGING_IN: 180}


def bind_rtp(local):
    """RTP socket on the IMS bearer at a port inside the firewall's RTP range."""
    rtp = socket.socket(socket.AF_INET6 if ":" in local else socket.AF_INET, socket.SOCK_DGRAM)
    for port in RTP_PORTS:
        try:
            rtp.bind((local, port))
            return rtp
        except OSError:
            continue
    rtp.close()
    raise RuntimeError("no free RTP port in %s" % RTP_PORTS)


def call_id(msg):
    return sip._hdr(msg, "Call-ID")


def number_of(header):
    """'<tel:+614...>;tag=x' / '<sip:+614...@d>' -> '+614...'"""
    uri = header.split("<", 1)[-1].split(">", 1)[0]
    return uri.split(":", 1)[-1].split("@", 1)[0].split(";", 1)[0]


class Call:
    """Common part: state changes reported to on_state(call, old, new, reason); media hooks."""

    def __init__(self, direction, number, on_state, media):
        self.direction, self.number, self.on_state, self.media = direction, number, on_state, media
        self.state = 0
        self.state_since = time.monotonic()
        self.media_started = False

    def set_state(self, new, reason):
        if new == self.state:
            return
        old, self.state = self.state, new
        self.state_since = time.monotonic()
        self.on_state(self, old, new, reason)

    def timed_out(self, now=None):
        """-> seconds spent in the current state if that is past its STATE_TIMEOUT_S, else None."""
        limit = STATE_TIMEOUT_S.get(self.state)
        spent = (time.monotonic() if now is None else now) - self.state_since
        return spent if limit is not None and spent > limit else None

    def give_up(self):
        """End a call that stopped progressing: tell the far side if we can, then free the slot.
        The local end happens even if sending fails (the transport may be what broke)."""
        try:
            self._abandon()
        except Exception as err:
            print("call give-up: could not notify the far end: %r" % err, file=sys.stderr)
        self.end(REASON_ERROR)

    def _abandon(self):
        pass

    def start_media(self, remote_sdp):
        try:
            self.media.connected(remote_sdp)
            self.media_started = True
        except Exception as err:                        # media failure must not drop signalling
            print("call media start failed: %r" % err, file=sys.stderr)

    def end(self, reason):
        if self.media_started:
            try:
                self.media.ended()
            except Exception as err:
                print("call media stop failed: %r" % err, file=sys.stderr)
            self.media_started = False
        self.set_state(TERMINATED, reason)


class MoCall(Call):
    def __init__(self, cfg, send, reg_200, number, pani, on_state, media, rtp_port):
        super().__init__("outgoing", number, on_state, media)
        self.send = send
        driver = sip_call.CallDriver(cfg, None, reg_200)         # only for addressing helpers
        self.dialog = sip_call.CallDialog(cfg, driver.from_aor, driver.contact_user, driver.service_route)
        self.dialog.rtp_port = rtp_port
        self.target = driver._target_uri(number)
        self.cfg, self.pani = cfg, pani
        self.remote_sdp = ""          # the far end's answer: in a reliable 18x or in the 200

    @property
    def call_id(self):
        return self.dialog.call_id

    def start(self):
        sdp = sip_call.build_sdp_offer(self.cfg.local_ip, self.dialog.rtp_port, preconditions=TELSTRA_PRECONDITIONS,
                                       codecs=getattr(self.cfg, "offer_codecs", "all"))
        self.send(self.dialog.build_invite(self.target, sdp, pani=self.pani, preconditions=TELSTRA_PRECONDITIONS))
        self.set_state(DIALING, REASON_OUTGOING_STARTED)

    def on_response(self, msg):
        method = (sip._hdr(msg, "CSeq") or "").split()[-1:] or ["?"]
        if method[0].upper() != "INVITE" or self.state == TERMINATED:
            return
        code = sip.parse_response(msg)["code"] or 0
        body = sip_call.sdp_body(msg) if 180 <= code < 300 else ""
        if "m=audio" in body:
            self.remote_sdp = body
        if 180 <= code < 200:
            self.dialog.learn_dialog(msg)
            if sip_call.requires(msg, "100rel") and sip_call.rseq(msg):
                self.send(self.dialog.build_prack(msg))
            self.set_state(RINGING_OUT, REASON_OUTGOING_STARTED)
        elif 200 <= code < 300:
            self.send(self.dialog.build_ack(msg))
            self.set_state(ACTIVE, REASON_ACCEPTED)
            self.start_media(self.remote_sdp)
        elif code >= 300:
            self.send(self.dialog.build_ack_nonok(msg))
            self.end(REASON_REFUSED_OR_BUSY if code in (480, 486, 487, 600, 603) else REASON_ERROR)

    def on_request(self, msg):
        self.send(sip.build_response(msg, 200, "OK"))
        if sip.is_method(msg, "BYE"):
            self.end(REASON_TERMINATED)

    def hangup(self):
        if self.state == ACTIVE:
            self.send(self.dialog.build_bye())
        elif self.state in (DIALING, RINGING_OUT):
            self.send(self.dialog.build_cancel())
        self.end(REASON_TERMINATED)

    def _abandon(self):
        if self.state == RINGING_OUT:           # CANCEL needs the dialog a provisional response gave us
            self.send(self.dialog.build_cancel())


class MtCall(Call):
    def __init__(self, cfg, send, invite, on_state, media, rtp_port):
        super().__init__("incoming", number_of(sip._hdr(invite, "P-Asserted-Identity") or sip._hdr(invite, "From") or ""),
                         on_state, media)
        self.cfg, self.send, self.invite = cfg, send, invite
        self.answerer = CallAnswerer(cfg, send, answer=False, rtp_port=rtp_port, log=lambda *a: None)
        self.uas_cseq = 0

    @property
    def call_id(self):
        return call_id(self.invite)

    def start(self):
        self.answerer.on_request(self.invite)               # 100 Trying + 180 Ringing
        self.set_state(RINGING_IN, REASON_INCOMING_NEW)

    def accept(self):
        offer = self.invite.split("\r\n\r\n", 1)[1] if "\r\n\r\n" in self.invite else ""
        answer = sip_call.build_sdp_answer(offer, self.cfg.local_ip, self.answerer.rtp_port)
        if answer is None:
            self.send(self.answerer._invite_response(488, "Not Acceptable Here"))
            self.end(REASON_ERROR)
            return
        self.send(self.answerer._invite_response(200, "OK", body=answer))
        self.answerer.state = "answered"
        self.set_state(ACTIVE, REASON_ACCEPTED)
        self.start_media(sip_call.answered_media(offer, answer))

    def on_request(self, msg):
        self.answerer.on_request(msg)                       # ACK / CANCEL (200 + 487) / BYE (200)
        if sip.is_method(msg, "CANCEL") or sip.is_method(msg, "BYE"):
            self.end(REASON_TERMINATED)

    def on_response(self, msg):
        pass                                                # responses to our BYE need no action

    def hangup(self):
        if self.state == RINGING_IN:
            self.send(self.answerer._invite_response(603, "Decline"))
        elif self.state == ACTIVE:
            self.send(self.build_bye())
        self.end(REASON_TERMINATED)

    def _abandon(self):
        if self.state == RINGING_IN:            # caller's CANCEL never reached us: close the INVITE
            self.send(self.answerer._invite_response(480, "Temporarily Unavailable"))

    def build_bye(self):
        """BYE from the answering side: To/From swapped from the INVITE, our to-tag on From,
        sent to the caller's Contact through the INVITE's Record-Route (UAS keeps its order)."""
        self.uas_cseq += 1
        inv = self.invite
        target = (sip._hdr(inv, "Contact") or "").split("<", 1)[-1].split(">", 1)[0]
        lines = ["BYE %s SIP/2.0" % target,
                 "Via: SIP/2.0/%s %s;branch=z9hG4bK%s;rport" % (getattr(self.cfg, "transport", "TCP"),
                                                             sip.hostport(self.cfg.local_ip, self.cfg.local_port), sip._token(12)),
                 "Max-Forwards: 70"]
        lines += ["Route: " + rr for rr in sip._all_hdr(inv, "Record-Route")]
        to_uri = (sip._hdr(inv, "To") or "").split(";tag=")[0]
        lines += ["From: %s;tag=%s" % (to_uri, self.answerer.to_tag),
                  "To: " + (sip._hdr(inv, "From") or ""),
                  "Call-ID: " + self.call_id,
                  "CSeq: %d BYE" % self.uas_cseq] + list(getattr(self.cfg, "extra_headers", [])) + ["Content-Length: 0", "", ""]
        return "\r\n".join(lines)
