"""Long-running IMS agent: keeps the VoLTE registration up and runs calls and SMS for a UI.

One thread owns the IMS session and its SIP transport. Commands (dial / accept / hang up /
send SMS) arrive on a queue from any thread; everything that happens is reported through
on_event(kind, payload), called on the agent thread:
  ("registered", own_number)          ("unregistered", None)
  ("call_incoming", (key, number))    ("call_state", (key, old, new, reason))
  ("sms_received", sms dict)          ("sms_state", (key, ok))
"""
import itertools, queue, threading, time, traceback
import sip, sms_ims, volte_login
import call_state_ipc
from call_hooks import ApVoiceHooks
from ims_calls import MoCall, MtCall, TERMINATED, REASON_ERROR, REASON_REFUSED_OR_BUSY, bind_rtp
from ims_session import ImsSession, self_number
import ims_reg_keeper
from ims_reg_keeper import RegistrationKeeper, REREGISTER

RETRY_MIN_S, RETRY_MAX_S = 20, 300   # doubling: repeated PDP re-activation can wedge the modem


def next_retry_s(previous_s):
    """Delay before the next registration attempt. A registration that was working is retried at
    once (0 s; every second unregistered loses calls); repeated failures back off 20 s doubling to 300 s."""
    return RETRY_MIN_S if previous_s == 0 else min(previous_s * 2, RETRY_MAX_S)
RECV_S = 0.5


class ImsAgent(threading.Thread):
    def __init__(self, on_event, slot, log=print):
        super().__init__(daemon=True, name="ims-agent")
        self.on_event, self.slot, self.log = on_event, slot, log
        self.commands = queue.Queue()
        self.session = self.cfg = self.sms = self.smsc = None
        self.keeper = None                       # refresh timers of the current registration
        self.reregister_wanted = False           # the network asked for a new registration
        self.call = self.call_key = self.rtp = None
        self.pending_sms = []                    # keys of MO SMS awaiting their submit report, oldest first
        self.mt_keys = itertools.count(1)
        self.stopping = False

    # ---- commands, safe from any thread ----
    def dial(self, key, number):
        self.commands.put(("dial", key, number))

    def accept(self, key):
        self.commands.put(("accept", key, None))

    def hangup(self, key):
        self.commands.put(("hangup", key, None))

    def send_dtmf(self, key, digits):
        self.commands.put(("dtmf", key, digits))

    def send_sms(self, key, number, text):
        self.commands.put(("sms", key, (number, text)))

    def stop(self):
        self.stopping = True

    # ---- agent thread ----
    def run(self):
        retry_s = RETRY_MIN_S
        while not self.stopping:
            try:
                self._ensure_registered()
                retry_s = 0
                self._run_commands()
                self._receive_once()
                self._expire_call()
            except Exception as err:                       # never die: drop the session and retry
                self.log("ims agent error: %r; re-registering in %ds" % (err, retry_s))
                self.log(traceback.format_exc().rstrip())
                self._teardown()
                time.sleep(retry_s)
                retry_s = next_retry_s(retry_s)
        self._teardown()

    def _expire_call(self):
        """Free the call slot from a call stuck in setup (see ims_calls.STATE_TIMEOUT_S)."""
        if not self.call:
            return
        spent = self.call.timed_out()
        if spent is not None:
            self.log("call %s (%s): stuck in state %d for %d s; giving up" % (
                self.call_key, self.call.direction, self.call.state, spent))
            self.call.give_up()

    def _registered(self):
        return self.session is not None

    def _ensure_registered(self):
        if self._registered():
            self._keep_registered()
            return
        self._teardown()
        session = ImsSession(log=self.log, slot=self.slot)
        self.session = session
        if not session.start():
            raise RuntimeError("IMS registration failed")
        self._bind_registration()

    def _bind_registration(self):
        """Use the session's (new) registration: request config, SMS, modem state, upkeep timers."""
        session = self.session
        reg = session.reg
        self.cfg = volte_login.Config(impi=session.ids["impi"], impu=session.ids["impu"], home=session.ids["home"],
                                      pcscf=session.pcscf, local_ip=session.local, local_port=reg.local_port,
                                      transport="TCP", extra_headers=reg.request_headers, instance=reg.instance,
                                      route_preload=reg.pcscf_route)
        self.sms = sms_ims.SMSoIP(session.from_aor, session.local, reg.local_port, session.route,
                                  reg.transport.send_b, reg.transport.recv_b, log=self.log, transport="TCP",
                                  extra_headers=reg.request_headers, pani=session.pani)
        self.smsc = sms_ims.read_smsc(session.ril)
        call_state_ipc.ims_registration(session.ril, True, self.log)
        self.keeper = RegistrationKeeper(reg.expires)
        self._registration_ok(reg.reg_200)
        self._subscribe_reg()
        self.on_event("registered", self_number(reg.reg_200, session.ril))

    # ---- registration upkeep (TS 24.229 5.1.1.3-5.1.1.7) ----
    def _keep_registered(self):
        now = time.time()
        if self.keeper.expired(now):
            raise RuntimeError("IMS registration expired without a successful refresh")
        if self.reregister_wanted and not self.call:          # a call keeps the old binding until it ends
            self._reregister_in_place()
            return
        if self.keeper.register_due(now):
            self._send(self.session.reg.refresh_request())
            self.keeper.register_at = now + ims_reg_keeper.RETRY_S   # resent if no answer comes
        if self.keeper.subscribe_due(now):
            self._subscribe_reg()

    def _reregister_in_place(self):
        self.reregister_wanted = False
        self.log("re-registering (new authentication) on the same IMS PDN")
        if not self.session.reregister():
            raise RuntimeError("IMS re-registration failed")
        self._bind_registration()

    def _registration_ok(self, reg_200):
        expires = self.keeper.registered(reg_200, self.session.reg.contact_hostport, time.time())
        self.log("IMS registration valid %d s; refresh in %d s" % (expires, self.keeper.register_at - time.time()))

    def _subscribe_reg(self):
        """SUBSCRIBE to our own reg event: the network then NOTIFYs deregistration and re-authentication."""
        reg = self.session.reg
        self._send(sip.build_subscribe(reg.dialog, ims_reg_keeper.SUBSCRIBE_EXPIRES_S, route=self.session.route,
                                       aor=self.session.from_aor, extra_headers=reg.request_headers))
        self.keeper.retry_subscribe(time.time())                 # until the 2xx arrives

    def _on_register_response(self, msg):
        code = sip.parse_response(msg)["code"] or 0
        if code < 200:
            return
        if self.session.reg.refreshed(msg):
            self._registration_ok(msg)
            return
        self.log("registration refresh -> %d: new registration needed" % code)
        self.reregister_wanted = True                            # 401 = re-authenticate (5.1.1.5.1)

    def _on_subscribe_response(self, msg):
        code = sip.parse_response(msg)["code"] or 0
        if 200 <= code < 300:
            self.keeper.subscribed(msg, time.time())
            self.log("reg-event subscription active (%d)" % code)
        elif code >= 300:
            self.log("reg-event SUBSCRIBE -> %d; retrying" % code)

    def _on_reg_notify(self, msg):
        self._send(sip.build_response(msg, 200, "OK"))
        if "terminated" in (sip._hdr(msg, "Subscription-State") or ""):
            self.keeper.retry_subscribe(time.time())
        self.log("reg-event NOTIFY: our contact %s" % ims_reg_keeper.our_contacts(msg, self.session.reg.contact_hostport))
        if ims_reg_keeper.notify_action(msg, self.session.reg.contact_hostport) == REREGISTER:
            self.log("network changed our registration (reg-event NOTIFY): re-registering")
            self.reregister_wanted = True

    def _teardown(self):
        if self.call:
            self.call.end(REASON_ERROR)
        if self.session:
            if self.session.ril:
                call_state_ipc.ims_registration(self.session.ril, False, self.log)
            self.session.stop()
            self.on_event("unregistered", None)
        self.session = self.sms = self.keeper = None
        self.reregister_wanted = False
        for key in self.pending_sms:
            self.on_event("sms_state", (key, False))
        self.pending_sms = []

    def _send(self, text):
        self.session.reg.transport.send(text)

    def _run_commands(self):
        while True:
            try:
                command, key, arg = self.commands.get_nowait()
            except queue.Empty:
                return
            {"dial": self._dial, "accept": self._accept, "hangup": self._hangup, "sms": self._send_sms,
             "dtmf": self._send_dtmf}[command](key, arg)

    def _dial(self, key, number):
        if self.call:
            self.on_event("call_state", (key, 0, TERMINATED, REASON_REFUSED_OR_BUSY))
            return
        self.call_key, self.rtp = key, bind_rtp(self.session.local)
        self.call = MoCall(self.cfg, self._send, self.session.reg.reg_200, number, self.session.pani,
                           self._on_call_state, ApVoiceHooks(self.rtp, self.log), self.rtp.getsockname()[1])
        self.call.start()

    def _accept(self, key, _):
        if self.call and key == self.call_key and isinstance(self.call, MtCall):
            self.call.accept()

    def _hangup(self, key, _):
        if self.call and key == self.call_key:
            self.call.hangup()

    def _send_dtmf(self, key, digits):
        if not (self.call and key == self.call_key):
            return
        if not self.call.media.send_dtmf(digits):
            self.log("DTMF %r not sent: no voice stream or no telephone-event negotiated" % digits)

    def _send_sms(self, key, arg):
        number, text = arg
        self.session.reg.transport.send_b(self.sms.submit_message(number, text, self.smsc or ""))
        self.pending_sms.append(key)

    def _on_call_state(self, call, old, new, reason):
        self.log("call %s (%s): state %d -> %d, reason %d" % (self.call_key, call.direction, old, new, reason))
        self.on_event("call_state", (self.call_key, old, new, reason))
        if new == TERMINATED:
            if self.rtp:
                self.rtp.close()
            self.call = self.call_key = self.rtp = None

    def _receive_once(self):
        msg = self.session.reg.transport.recv(RECV_S)
        if not msg:
            return
        if msg.startswith("SIP/2.0"):
            self._on_response(msg)
        else:
            self._on_request(msg)

    def _on_response(self, msg):
        method = ((sip._hdr(msg, "CSeq") or "").split() or ["?"])[-1].upper()
        if method == "REGISTER":
            self._on_register_response(msg)
        elif method == "SUBSCRIBE":
            self._on_subscribe_response(msg)
        elif self.call and sip._hdr(msg, "Call-ID") == self.call.call_id:
            self.call.on_response(msg)
        elif method == "MESSAGE" and (sip.parse_response(msg)["code"] or 0) >= 300 and self.pending_sms:
            self.on_event("sms_state", (self.pending_sms.pop(0), False))

    def _on_request(self, msg):
        if sip.is_method(msg, "NOTIFY") and (sip._hdr(msg, "Event") or "").split(";")[0].strip() == "reg":
            self._on_reg_notify(msg)
        elif self.call and sip._hdr(msg, "Call-ID") == self.call.call_id:
            self.call.on_request(msg)
        elif sip.is_method(msg, "INVITE"):
            self._incoming_call(msg)
        elif sip.is_method(msg, "MESSAGE"):
            self._incoming_message(msg)
        else:
            self._send(sip.build_response(msg, 200, "OK"))

    def _incoming_call(self, invite):
        if self.call:
            self._send(sip.build_response(invite, 486, "Busy Here"))
            return
        self.call_key, self.rtp = "mt-%d" % next(self.mt_keys), bind_rtp(self.session.local)
        self.call = MtCall(self.cfg, self._send, invite, self._on_call_state, ApVoiceHooks(self.rtp, self.log),
                           self.rtp.getsockname()[1])
        self.on_event("call_incoming", (self.call_key, self.call.number))
        self.call.start()

    def _incoming_message(self, msg):
        kind, value = self.sms.handle_request(msg.encode("latin-1"))
        if kind == "deliver":
            self.on_event("sms_received", value)
        elif kind == "report" and self.pending_sms:
            self.on_event("sms_state", (self.pending_sms.pop(0), bool(value and value.get("ok"))))
