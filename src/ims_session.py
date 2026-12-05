"""One registered IMS session owned by our stack: take the modem (booted by cpboot.py, radio on
via radio_on.py), bring up the IMS PDN, plumb its rmnet, route to the P-CSCF, and register
(TCP + IPsec sec-agree when the carrier asks). stop() undoes all of it; the modem stays up."""
import re
import ril4, sip, volte_login
from bearer import Bearer, iface_for_cid
from iproute import run_ignoring_errors
from ims_register_ipsec import SecureRegistration

IMS_ROUTE_TABLE = 9000      # source-routing table (and rule prio) for the IMS PDN; ahead of main
# IPsec is used only by this IMS stack on the phone: anything left at session start is stale
XFRM_FLUSH = (["ip", "xfrm", "state", "flush"], ["ip", "xfrm", "policy", "flush"])

def self_number(reg_200, ril):
    """Own number: EF_MSISDN, else the tel:/sip: number in the 200's P-Associated-URI."""
    try:
        n = ril.get_msisdn()
        if n:
            return n if n.startswith("+") else "+" + n
    except Exception:
        pass
    pau = sip._hdr(reg_200 or "", "P-Associated-URI") or ""
    m = re.search(r"<tel:(\+?[0-9]+)>", pau) or re.search(r"<sip:(\+?[0-9]+)@", pau)
    return "+" + m.group(1).lstrip("+") if m else None

class ImsSession:
    def __init__(self, apn="ims", user_agent=None, pani=None, log=print, slot=None):
        """slot: SIM slot to use; None picks whichever answers (env MODEM_SLOT forces one)."""
        self.apn, self.user_agent, self.pani_override, self.log = apn, user_agent, pani, log
        self.slot = slot
        self.ril = self.reg = self.routed = None

    def start(self):
        """-> True when registered. Attributes after: ril, imsi, ids, pcscf, local, iface, pani, reg."""
        if self.slot is None:
            self.ril, slot = ril4.Ril4.open_active()
        else:
            self.ril, slot = ril4.Ril4.open_slot(self.slot), self.slot
        self.log("modem on slot %d (/dev/umts_ipc%d)" % (slot, slot))
        self.imsi = self.ril.get_imsi()
        self.ids = volte_login.derive_identities(self.imsi, self.imsi[:3], self.imsi[3:5])
        self.log("IMSI %s  identity %s" % (self.imsi, self.ids["impu"]))
        disc = self.ril.discover_pcscf(apn=self.apn)
        if not disc:
            raise RuntimeError("no 0x0d/09 with a P-CSCF after activating APN %r" % self.apn)
        self.pcscf, self.local = disc["pcscf"][0], disc["local_ip"]
        self.iface = iface_for_cid(disc["cid"])
        self.log("P-CSCF %s  local %s  cid %d  iface %s" % (self.pcscf, self.local, disc["cid"], self.iface))
        self.routed = Bearer(self.iface, [self.local], IMS_ROUTE_TABLE)   # set first: stop() cleans up a partial setup
        self.routed.up()
        for argv in XFRM_FLUSH:                                  # SAs an earlier session left behind
            run_ignoring_errors(argv)
        self.pani = self.pani_override or self._modem_pani()
        self.instance = sip.imei_instance(self.ril.get_imei())   # the device's genuine IMEI (RFC 7254)
        self.log("PANI %s  instance %s" % (self.pani, self.instance))
        return self._register()

    def _register(self):
        self.reg = SecureRegistration(self.ril, self.ids["impi"], self.ids["impu"], self.ids["home"],
                                      self.local, self.pcscf, instance=self.instance,
                                      user_agent=self.user_agent, pani=self.pani, log=self.log)
        ok = self.reg.register()
        self.log("IMS registration: %s" % ("200 OK" if ok else "FAILED"))
        return ok

    def reregister(self):
        """New registration (new AKA, SAs, connection) on the same PDN and address, after the
        network asked for re-authentication or dropped our binding. -> True when registered."""
        self.reg.close()                                         # its SAs and connection
        return self._register()

    def _modem_pani(self):
        reg_state = self.ril.txn(0x08, 0x05, ril4.GET, bytes([0xff, 0x03]))   # NET_REGIST, PS domain
        return ril4.lte_pani(reg_state.payload if reg_state else None, self.imsi[:3], self.imsi[3:5])

    @property
    def from_aor(self):
        return sip.assoc_sip_uri(self.reg.reg_200) or self.ids["impu"]

    @property
    def route(self):
        """Preloaded Route for new requests: P-CSCF protected port, then Service-Route."""
        return ", ".join(r for r in (self.reg.pcscf_route, sip._hdr(self.reg.reg_200, "Service-Route")) if r)

    def stop(self):
        if self.reg:
            self.reg.deregister()
            self.reg.close()
        if self.ril:
            self.ril.deactivate_pdp(ril4.IMS_CID)                # leave no IMS context for the next run
        if self.routed:
            self.routed.down()
        if self.ril:
            try: self.ril.close()
            except OSError: pass
