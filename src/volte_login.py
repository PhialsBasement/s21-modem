#!/usr/bin/env python3
"""VoLTE/IMS login on the S21 driven natively from Linux: ril4 (modem) + sip + ims_aka.

Flow (RFC 3261/3310, 3GPP IMS):
  1. bring up the IMS PDN via the modem -> local IP + P-CSCF (+ ISIM identities).
  2. send unauthenticated REGISTER to the P-CSCF.
  3. receive 401 with AKAv1-MD5 nonce = b64(RAND||AUTN).
  4. run the USIM via ril4.uicc_aka(RAND,AUTN) -> fresh RES/CK/IK (DYNAMIC, no replay).
  5. send authenticated REGISTER (Authorization: Digest ... response=<from RES>).
  6. expect 200 OK -> registered.

What is complete and tested offline: steps 2-6 (the SIP+AKA state machine) and the
identity derivation. Step 1's PDP-activation field map is not fully reversed yet, so
pass pcscf/local_ip from a capture (NOTES: live P-CSCF 10.5.236.174/166) until it is.
Run live only with rild stopped; reboot the CP afterwards (see NOTES).
"""
import socket, time
import sip, ims_aka

def derive_identities(imsi, mcc, mnc):
    """3GPP TS 23.003 private/public identities when the ISIM has none (USIM-only).
    mnc padded to 3 digits in the home domain."""
    mnc3 = mnc.zfill(3)
    home = "ims.mnc%s.mcc%s.3gppnetwork.org" % (mnc3, mcc)
    impi = "%s@%s" % (imsi, home)                       # private id
    impu = "sip:%s@%s" % (imsi, home)                   # temporary public id
    return {"impi": impi, "impu": impu, "home": home}

class Config:
    def __init__(self, imsi=None, mcc=None, mnc=None, impi=None, impu=None, home=None,
                 pcscf=None, local_ip=None, local_port=5060, pcscf_port=5060,
                 apn="ims", expires=600000, transport="UDP", extra_headers=(), instance=None,
                 route_preload=None, offer_codecs="all"):
        if impi is None and imsi is not None:
            d = derive_identities(imsi, mcc, mnc); impi, impu, home = d["impi"], d["impu"], d["home"]
        self.impi, self.impu, self.home = impi, impu, home
        self.pcscf, self.local_ip = pcscf, local_ip
        self.local_port, self.pcscf_port = local_port, pcscf_port
        self.apn, self.expires = apn, expires
        # TCP/IPsec sessions: Via transport, sec-agree headers, real instance id, P-CSCF route
        self.transport, self.extra_headers = transport, list(extra_headers)
        self.instance, self.route_preload = instance, route_preload
        self.offer_codecs = offer_codecs

class UDPTransport:
    def __init__(self, local_ip, local_port, pcscf, pcscf_port, timeout=5.0):
        self.s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.s.bind((local_ip, local_port))
        except OSError:
            self.s.bind((local_ip, 0))
        self.s.settimeout(timeout)
        self.dst = (pcscf, pcscf_port)
    def sendrecv(self, msg):
        self.s.sendto(msg.encode(), self.dst)
        data, _ = self.s.recvfrom(65535)
        return data.decode("utf-8", "replace")
    def close(self):
        self.s.close()

class VoLTELogin:
    def __init__(self, ril, config, transport=None, log=print):
        self.ril, self.cfg, self.log = ril, config, log
        self.transport = transport

    def bring_up_pdn(self):
        """Best-effort IMS PDN via the modem. Field map incomplete -> if the config already
        has pcscf+local_ip (from a capture), use them. Returns (local_ip, pcscf)."""
        if self.cfg.pcscf and self.cfg.local_ip:
            self.log("PDN: using supplied P-CSCF %s / local %s" % (self.cfg.pcscf, self.cfg.local_ip))
            return self.cfg.local_ip, self.cfg.pcscf
        # TODO: GPRS_PDP_CONTEXT (0x0d/01 define, 0x0d/04 set/activate) field map pending;
        # the response carries local IP + P-CSCF (seen live on rmnet5). Not yet assembled.
        raise NotImplementedError("PDN activation field map not reversed; supply pcscf/local_ip")

    def register(self):
        cfg = self.cfg
        if self.transport is None:
            self.transport = UDPTransport(cfg.local_ip, cfg.local_port, cfg.pcscf, cfg.pcscf_port)
        d = sip.new_dialog(cfg.impu, cfg.home, cfg.local_ip, cfg.local_port)
        self._dialog = d
        self.reg_200 = None
        uri = "sip:" + cfg.home
        import random
        sc = ("ipsec-3gpp; alg=hmac-sha-1-96; ealg=null; spi-c=%d; spi-s=%d; port-c=%d; port-s=%d"
              % (random.randint(10000, 99999), random.randint(10000, 99999), 6100, 6101))

        self.log("REGISTER (initial, IMPI=%s) ->" % cfg.impi)
        raw = self.transport.sendrecv(sip.build_register(d, cfg.expires, impi=cfg.impi, sec_client=sc))
        resp = sip.parse_response(raw)
        self.log("  <- %s %s" % (resp["code"], resp["reason"]))
        if resp["code"] == 200:
            self.reg_200 = raw
            return True, resp
        if resp["code"] != 401:
            return False, resp
        chal = sip.parse_www_authenticate(resp["headers"]["www-authenticate"][0])
        self.log("  challenge: algorithm=%s qop=%s" % (chal.get("algorithm"), chal.get("qop")))
        self.security_server = sip._hdr(raw, "Security-Server")
        self.log("  Security-Server (IPsec reqd?): %s" % self.security_server)
        auth, keys = ims_aka.authenticate(chal, self.ril, cfg.impi, chal.get("realm", cfg.home), uri)
        self.log("  USIM AKA ok: RES=%dB CK=%dB IK=%dB" % (len(keys["res"]), len(keys["ck"]), len(keys["ik"])))
        self.log("REGISTER (authenticated) ->")
        raw2 = self.transport.sendrecv(sip.build_register(d, cfg.expires, auth))
        resp2 = sip.parse_response(raw2)
        self.log("  <- %s %s" % (resp2["code"], resp2["reason"]))
        if resp2["code"] == 200:
            self.reg_200 = raw2
        return resp2["code"] == 200, resp2

    def deregister(self):
        """Clear all bindings for the IMPU (Contact:* Expires:0) so the next REGISTER is treated
        as initial and the S-CSCF must issue a 401 AKA challenge."""
        import random
        d = sip.new_dialog(self.cfg.impu, self.cfg.home, self.cfg.local_ip, self.cfg.local_port)
        sc = "ipsec-3gpp; alg=hmac-sha-1-96; ealg=null; spi-c=%d; spi-s=%d; port-c=6100; port-s=6101" % (
            random.randint(10000, 99999), random.randint(10000, 99999))
        self.log("DEREGISTER (Contact:* Expires:0) ->")
        resp = sip.parse_response(self.transport.sendrecv(
            sip.build_register(d, 0, impi=self.cfg.impi, sec_client=sc, contact_star=True)))
        self.log("  <- %s %s" % (resp["code"], resp["reason"]))
        return resp["code"]

    def subscribe_reg(self, expires=600000):
        """SUBSCRIBE to our own reg event so the network can NOTIFY us (incl. network dereg)."""
        route = sip._hdr(self.reg_200 or "", "Service-Route")
        aor = sip.assoc_sip_uri(self.reg_200) or (
            "sip:" + (self._dialog["impu"][4:] if self._dialog["impu"].startswith("sip:") else self._dialog["impu"]))
        self.log("  subscribing as registered AOR: %s" % aor)
        raw = self.transport.sendrecv(sip.build_subscribe(self._dialog, expires, "reg", route=route, aor=aor))
        resp = sip.parse_response(raw)
        self.log("SUBSCRIBE reg -> %s %s" % (resp["code"], resp["reason"]))
        return resp["code"] in (200, 202)

    def watch_reg(self, seconds=60, on_event=None):
        """Listen for NOTIFYs; answer 200; surface reg state (active / network dereg)."""
        import time as _t
        end = _t.time() + seconds
        while _t.time() < end:
            msg = self.transport.recv(max(0.5, end - _t.time()))
            if not msg:
                continue
            if sip.is_method(msg, "NOTIFY"):
                self.transport.send(sip.build_response(msg, 200, "OK"))
                body = msg.split("\r\n\r\n", 1)[1] if "\r\n\r\n" in msg else ""
                states = sip.parse_reginfo(msg)
                self.log("NOTIFY from network -> reg states: %s" % states)
                if body.strip():
                    self.log("  reginfo body: %s" % " ".join(body.split())[:400])
                for aor, st, cst in states:
                    if st == "terminated" or cst in ("terminated", "deactivated", "unregistered", "rejected"):
                        self.log("*** NETWORK DEREGISTERED us (reg=%s contact=%s) ***" % (st, cst))
                        if on_event:
                            on_event("deregistered", msg)

    def login(self):
        self.cfg.local_ip, self.cfg.pcscf = self.bring_up_pdn()
        ok, info = self.register()
        self.log("IMS registration: %s" % ("SUCCESS" if ok else "FAILED"))
        return ok
