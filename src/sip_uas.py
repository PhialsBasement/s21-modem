"""Terminating side of a call (UAS, RFC 3261 s13.3): ring an incoming INVITE, then answer it
(200 + SDP answer) or leave it ringing; handles ACK, CANCEL (-> 200 + 487) and BYE (-> 200)."""
import sip, sip_call

class CallAnswerer:
    def __init__(self, cfg, send, answer=False, rtp_port=50000, log=print, on_answered=None):
        self.cfg, self.send, self.answer, self.rtp_port, self.log = cfg, send, answer, rtp_port, log
        self.on_answered = on_answered          # callback(answer_sdp) once we answer
        self.invite = None
        self.to_tag = sip._token(8)            # one tag for every response in this dialog
        self.state = "idle"                    # idle -> ringing -> answered -> ended
        self.events = []                       # what happened, for the runner/tests

    def on_request(self, msg):
        method = msg.split(" ", 1)[0].upper()
        self.events.append(method)
        handler = {"INVITE": self._invite, "ACK": self._ack, "CANCEL": self._cancel, "BYE": self._bye}.get(method)
        if handler:
            handler(msg)
            return
        self.send(sip.build_response(msg, 200, "OK"))
        self.log("  [MT] <= %s -> 200" % method)

    def _contact(self):
        user = self.cfg.impu.split(":", 1)[-1].split("@")[0]       # same user as our REGISTER Contact
        return "Contact: <sip:%s@%s>" % (user, sip.hostport(self.cfg.local_ip, self.cfg.local_port))

    def _invite_response(self, code, reason, body=""):
        """Response to the stored INVITE: dialog responses carry Contact + Record-Route."""
        extra = [self._contact()] + ["Record-Route: " + rr for rr in sip._all_hdr(self.invite, "Record-Route")]
        return sip.build_response(self.invite, code, reason, to_tag=self.to_tag,
                                  extra_headers=extra if code != 100 else (), body=body)

    def _invite(self, msg):
        if self.invite and sip._hdr(msg, "Call-ID") == sip._hdr(self.invite, "Call-ID"):
            return                             # retransmission; TCP needs no resend
        self.invite = msg
        self.log("  [MT] <= INVITE from %s" % sip._hdr(msg, "From"))
        self.send(self._invite_response(100, "Trying"))
        self.send(self._invite_response(180, "Ringing"))
        self.state = "ringing"
        self.log("  [MT] -> 180 Ringing")
        if not self.answer:
            return
        offer = msg.split("\r\n\r\n", 1)[1] if "\r\n\r\n" in msg else ""
        answer = sip_call.build_sdp_answer(offer, self.cfg.local_ip, self.rtp_port)
        if answer is None:
            self.send(self._invite_response(488, "Not Acceptable Here"))
            self.state = "ended"
            self.log("  [MT] -> 488 (no AMR/AMR-WB in the offer)")
            return
        if self.on_answered:
            self.on_answered(answer)
        self.send(self._invite_response(200, "OK", body=answer))
        self.state = "answered"
        self.log("  [MT] -> 200 OK (answered)")

    def _ack(self, msg):
        self.log("  [MT] <= ACK (%s)" % ("call established" if self.state == "answered" else "for our final response"))

    def _cancel(self, msg):
        self.send(sip.build_response(msg, 200, "OK", to_tag=self.to_tag))
        if self.state == "ringing":
            self.send(self._invite_response(487, "Request Terminated"))
        self.state = "ended"
        self.log("  [MT] <= CANCEL -> 200 + 487")

    def _bye(self, msg):
        self.send(sip.build_response(msg, 200, "OK"))
        self.state = "ended"
        self.log("  [MT] <= BYE -> 200")
