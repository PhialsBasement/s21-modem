"""IMS REGISTER over TCP with IPsec sec-agree (TS 33.203 / RFC 3329), as Telstra requires:
unprotected REGISTER -> 401 + Security-Server -> USIM AKA -> XFRM SAs -> protected REGISTER -> 200.
Without a Security-Server the authenticated REGISTER goes on the unprotected connection."""
import sip, ims_aka, ipsec_agree
from iproute import run_checked, run_ignoring_errors
from sip_tcp import TcpSipTransport

class SecureRegistration:
    def __init__(self, ril, impi, impu, home, local_ip, pcscf, pcscf_port=5060, expires=3600,
                 instance=None, user_agent=None, pani=None, log=print, run=run_checked):
        self.ril, self.impi, self.impu, self.home = ril, impi, impu, home
        self.local_ip, self.pcscf, self.pcscf_port = local_ip, pcscf, pcscf_port
        self.expires, self.instance, self.user_agent = expires, instance, user_agent
        self.pani, self.log, self.run = pani, log, run
        self.transport, self.reg_200, self.local_port = None, None, None
        self.teardown_cmds = []
        self.dialog = self.challenge = self.res = self.sec_client = self.sec_verify = None
        self.nc = 1                    # digest nonce count: the REGISTER that got 200 used 1
        self.request_headers = []      # sec-agree headers every later request must carry
        self.pcscf_route = None        # preloaded Route to the P-CSCF's protected port

    def register(self):
        ue = ipsec_agree.new_ue_endpoint()
        self.local_port = ue.port_s                  # Via/Contact advertise our protected server port
        dialog = sip.new_dialog(self.impu, self.home, self.local_ip, ue.port_s,
                                 instance=self.instance, transport="TCP",
                                 user_agent=self.user_agent)
        sec_client = ipsec_agree.security_client(ue)
        first = TcpSipTransport(self.local_ip, self.pcscf, self.pcscf_port)
        self.log("REGISTER (unprotected, TCP %s) ->" % sip.hostport(self.pcscf, self.pcscf_port))
        raw = first.sendrecv(sip.build_register(dialog, self.expires, impi=self.impi, sec_client=sec_client))
        code = sip.parse_response(raw)["code"]
        self.log("  <- %s" % raw.split("\r\n", 1)[0])
        if code == 200:
            self.transport, self.reg_200 = first, raw
            return True
        if code != 401:
            first.close()
            return False
        challenge = sip.parse_www_authenticate(sip._hdr(raw, "WWW-Authenticate") or "")
        auth, keys = ims_aka.authenticate(challenge, self.ril, self.impi,
                                          challenge.get("realm", self.home), "sip:" + self.home)
        self.dialog, self.challenge, self.res = dialog, challenge, keys["res"]
        self.log("  USIM AKA ok: RES %dB CK %dB IK %dB" % (len(keys["res"]), len(keys["ck"]), len(keys["ik"])))
        server = sip._hdr(raw, "Security-Server")
        if not server:
            self.log("  no Security-Server: digest-only on the unprotected connection")
            self.transport = first
            return self._finish(first.sendrecv(sip.build_register(dialog, self.expires, auth)))
        first.close()
        return self._register_protected(dialog, ue, server, sec_client, auth, keys)

    def _register_protected(self, dialog, ue, server, sec_client, auth, keys):
        chosen = ipsec_agree.choose(server)
        if not chosen:
            self.log("  no Security-Server entry we support: %s" % server)
            return False
        pcscf_ep, alg, ealg = chosen
        self.log("  sec-agree %s/%s, P-CSCF ports c=%d s=%d" % (alg, ealg, pcscf_ep.port_c, pcscf_ep.port_s))
        setup, self.teardown_cmds = ipsec_agree.xfrm_commands(
            self.local_ip, self.pcscf, ue, pcscf_ep, alg, ealg, keys["ck"], keys["ik"])
        for argv in setup:
            self.run(argv)
        self.transport = TcpSipTransport(self.local_ip, self.pcscf, pcscf_ep.port_s,
                                         local_port=ue.port_c, listen_port=ue.port_s)
        self.log("REGISTER (protected, TCP %s) ->" % sip.hostport(self.pcscf, pcscf_ep.port_s))
        # RFC 3329 / TS 24.229: later requests repeat Security-Verify and go via the protected port.
        self.request_headers = ["Require: sec-agree", "Proxy-Require: sec-agree",
                                "Supported: sec-agree", "Security-Verify: " + server]
        self.pcscf_route = "<sip:%s;lr>" % sip.hostport(self.pcscf, pcscf_ep.port_s)
        self.sec_client, self.sec_verify = sec_client, server
        return self._finish(self.transport.sendrecv(sip.build_register(
            dialog, self.expires, auth, sec_client=sec_client, sec_verify=server, pani=self.pani)))

    def _finish(self, raw):
        self.log("  <- %s" % raw.split("\r\n", 1)[0])
        if sip.parse_response(raw)["code"] != 200:
            self.log("  full response:\n" + raw)
            return False
        self.reg_200 = raw
        return True

    @property
    def contact_hostport(self):
        """Our registered contact address, as the network lists it in 200 OKs and reg-event NOTIFYs."""
        return sip.hostport(self.local_ip, self.local_port)

    def _authorization(self):
        """Authorization for a later REGISTER of this registration: the last nonce, next nonce count.
        None when the network registered us without a challenge."""
        if not self.challenge:
            return None
        self.nc += 1
        return ims_aka.authorization(self.challenge, self.res, self.impi,
                                     self.challenge.get("realm", self.home), "sip:" + self.home,
                                     nc="%08x" % self.nc)

    def refresh_request(self):
        """Re-REGISTER of the same binding over the same connection and SAs (TS 24.229 5.1.1.4.1);
        the caller sends it and hands the response to refreshed()."""
        return sip.build_register(self.dialog, self.expires, self._authorization(), sec_client=self.sec_client,
                                  sec_verify=self.sec_verify, pani=self.pani)

    def refreshed(self, response):
        """-> True when the refresh got 200 (the new 200 replaces the old one)."""
        if sip.parse_response(response)["code"] != 200:
            return False
        self.reg_200 = response
        return True

    def deregister(self):
        """Remove all our bindings (Contact: *, Expires: 0) so the network stops routing calls to
        this address once we are gone. Never raises: it runs on teardown."""
        if not (self.reg_200 and self.transport and self.challenge):
            return
        request = sip.build_register(self.dialog, 0, self._authorization(), contact_star=True,
                                     sec_client=self.sec_client, sec_verify=self.sec_verify, pani=self.pani)
        try:
            raw = self.transport.sendrecv(request)
            self.log("de-REGISTER <- %s" % raw.split("\r\n", 1)[0])
        except (OSError, TimeoutError) as err:
            self.log("de-REGISTER failed: %r" % err)
        self.reg_200 = None

    def close(self):
        if self.transport:
            self.transport.close()
        for argv in self.teardown_cmds:
            run_ignoring_errors(argv)
        self.teardown_cmds = []
