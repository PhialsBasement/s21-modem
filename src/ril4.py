#!/usr/bin/env python3
"""ril4 - native Samsung "IPC 4.1" modem client for the Exynos S21 (SM-G998B).
Speaks the protocol directly over /dev/umts_ipcN, no rild. See ../ril/NOTES.md.
Frame: [len u16 LE][mseq u8][aseq u8][main u8][sub u8][type u8][payload]; resp aseq==req mseq.
"""
import ipaddress, os, re, select, socket, time

EXEC, GET, SET, CFRM, EVENT = 1, 2, 3, 4, 5
MAIN = {0x01: "PWR", 0x02: "CALL", 0x04: "SMS", 0x05: "SEC", 0x07: "DISP", 0x08: "NET",
        0x0a: "MISC", 0x0d: "GPRS", 0x0f: "CFG", 0x10: "IMEI", 0x16: "IMS", 0x70: "IIL"}

# Fixed IMS context: rild's (capture: IMS cid 6 -> rmnet5), never the attach bearer. GPRS 0x0d/26
# returns the next FREE cid (6 after boot, 7 once 6 is up), so it can't name the IMS context.
IMS_CID = 6
INTERNET_CID = 5            # rild capture: internet cid 5 -> rmnet4
APN_TYPE_INTERNET, APN_TYPE_IMS = 0x02, 0x06
# 0x0d/04 action byte = the CP's PDN state (MAIN.bin name table @0x401E8EB4): 0 DEACTIVATED, 1 ACTIVATED,
# 3 ACTIVATED_IMS. Only ACTIVATED_IMS gives the PDN the CP's IMS property, which its voice engine needs.
PDP_DEACTIVATE, PDP_ACTIVATE, PDP_ACTIVATE_IMS = 0x00, 0x01, 0x03
PDP_DEACTIVATE_SETTLE_S = 2.0
PDP_ACTIVATE_WAIT_S = 10.0
DATA_ENABLE_SETTLE_S = 1.0

def modemd_socket(dev):
    """Where modemd shares `dev` (e.g. /dev/umts_ipc0 -> /run/modemd.umts_ipc0.sock)."""
    return "/run/modemd.%s.sock" % os.path.basename(dev)

def build(mseq, main, sub, typ, payload=b""):
    body = bytes([mseq & 0xff, 0x00, main, sub, typ]) + payload
    ln = len(body) + 2
    return bytes([ln & 0xff, (ln >> 8) & 0xff]) + body

class Frame:
    __slots__ = ("length", "mseq", "aseq", "main", "sub", "type", "payload", "raw")
    def __init__(self, b):
        self.raw = bytes(b); self.length = b[0] | (b[1] << 8)
        self.mseq, self.aseq, self.main, self.sub, self.type = b[2], b[3], b[4], b[5], b[6]
        self.payload = bytes(b[7:])
    def __repr__(self):
        return "Frame(%s/0x%02x sub=%d type=%d mseq=%d aseq=%d len=%d)" % (
            MAIN.get(self.main, "0x%02x" % self.main), self.main, self.sub, self.type,
            self.mseq, self.aseq, self.length)

def split_frames(b):
    out, off = [], 0
    while off + 7 <= len(b):
        n = b[off] | (b[off + 1] << 8)
        if n < 7 or off + n > len(b):
            out.append(Frame(b[off:])); break
        out.append(Frame(b[off:off + n])); off += n
    return out

class Ril4:
    def __init__(self, dev="/dev/umts_ipc1"):
        """`dev` is the modem device, or a modemd socket (path ending .sock) sharing it."""
        self._sock = None
        if dev.endswith(".sock"):
            self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            self._sock.connect(dev)
            self._sock.setblocking(False)
            self.fd = self._sock.fileno()
        else:
            self.fd = os.open(dev, os.O_RDWR | os.O_NONBLOCK)
        self._mseq = 0
        self.unsol = []
    def close(self):
        if self._sock:
            self._sock.close()
        else:
            os.close(self.fd)

    @classmethod
    def open_slot(cls, slot):
        """The modem for SIM slot `slot`: through modemd when it runs, else the device itself
        (the device allows one opener, so without modemd only one program can use it)."""
        dev = "/dev/umts_ipc%d" % slot
        shared = modemd_socket(dev)
        return cls(shared if os.path.exists(shared) else dev)
    def _next_mseq(self):
        self._mseq = (self._mseq % 254) + 1
        return self._mseq
    def send_raw(self, frame_bytes):
        os.write(self.fd, frame_bytes)
    def txn(self, main, sub, typ, payload=b"", timeout=2.0):
        mseq = self._next_mseq()
        os.write(self.fd, build(mseq, main, sub, typ, payload))
        end = time.time() + timeout
        while time.time() < end:
            r, _, _ = select.select([self.fd], [], [], end - time.time())
            if not r:
                continue
            try:
                data = os.read(self.fd, 8192)
            except BlockingIOError:
                continue
            for fr in split_frames(data):
                if fr.aseq == mseq and (fr.main == main or is_gen_res_for(fr, main, sub)):
                    return fr
                self.unsol.append(fr)
        return None

    # ---- decoded requests ---------------------------------------------------
    def get_serial(self, info_type=1):
        fr = self.txn(0x0A, 0x03, GET, bytes([info_type]))
        return parse_serial(fr) if fr else None
    def get_imei(self):
        return self.get_serial(1)
    def get_operator(self):
        """NET current operator 0x08/03 GET. -> dict(reg_state, rat, plmn) or None."""
        fr = self.txn(0x08, 0x03, GET)
        return parse_operator(fr.payload) if fr else None
    def get_reg_state_domain(self, domain):
        """NET_REGIST 0x08/05 GET for one domain (NET_DOMAIN_CS / NET_DOMAIN_PS)."""
        fr = self.txn(0x08, 0x05, GET, bytes([NET_SLOT_ANY, domain]))
        return parse_reg_state(fr.payload) if fr else None
    def get_version(self):
        """MISC version 0x0a/01 GET. -> dict(revision, hardware, model, chipset)."""
        fr = self.txn(0x0A, 0x01, GET, bytes([NET_SLOT_ANY]))
        return parse_version(fr.payload) if fr else None
    def get_signal_bars(self):
        """DISP icon info 0x07/01 GET. -> bars 0..4 (decode unconfirmed) or None."""
        fr = self.txn(0x07, 0x01, GET, bytes([NET_SLOT_ANY]))
        return parse_icon_bars(fr.payload) if fr else None
    def get_iccid(self):
        """ICCID from EF_ICCID (2FE2 under MF): 10 swapped-BCD bytes. -> digits or None."""
        self.sim_apdu(bytes.fromhex("00a4000c023f0000"))         # SELECT MF
        _, sw = self.sim_apdu(bytes.fromhex("00a4000c022fe200"))  # SELECT EF_ICCID
        if sw != 0x9000:
            return None
        body, sw = self.sim_apdu(bytes.fromhex("00b000000a"))     # READ BINARY 10
        return swapped_bcd(body) if sw == 0x9000 and body else None
    def get_serving_network(self):
        fr = self.txn(0x08, 0x03, GET)
        return parse_serving_network(fr) if fr else None
    def get_reg_state(self):
        return self.txn(0x08, 0x05, GET)
    def uicc_aka(self, rand, autn, auth_type=2):
        payload = bytes([auth_type, len(rand)]) + rand + bytes([len(autn)]) + autn
        fr = self.txn(0x05, 0x09, GET, payload, timeout=5.0)
        return parse_aka(fr) if fr else None
    def radio_on(self):
        """Post-CP-boot bring-up in rild's order (att.trace): enable modem, SIM power on,
        PWR_PHONE_STATE [01 00] then [02 02] = radio ON; the modem then attaches by itself."""
        steps = [(0x01, 0x09, SET, b"\x01"),          # PWR_ENABLE_MODEM
                 (0x05, 0x0d, SET, b"\x01"),          # SEC_SIM_POWER on
                 (0x01, 0x07, EXEC, b"\x01\x00"),     # PWR_PHONE_STATE 1
                 (0x01, 0x07, EXEC, b"\x02\x02")]     # PWR_PHONE_STATE 2: radio ON
        for main, sub, typ, payload in steps:
            self.send_raw(build(self._next_mseq(), main, sub, typ, payload))
            self._collect(1.0)
    def set_ims_reg_state(self, state, mask, net_type, ecmp, rat, ext=0):
        return self.txn(0x16, 0x08, SET, bytes([state, mask, net_type, ecmp, rat, ext]))

    # ---- generic discovery (no Android state, no hardcode) -----------------
    # PDP frame field layout (reversed from capture):
    #   DEFINE 0x0d/01 payload = [0x01][cid][apn_type][APN ascii, NUL-padded]...[pdp_type @ off 126], len 142
    #   SET    0x0d/04 payload = [action][cid] + zero-pad, len 241   (action: PDP_DEACTIVATE / _ACTIVATE / _ACTIVATE_IMS)
    PDP_DEFINE_LEN, PDP_SET_LEN, PDP_PDPTYPE_OFF = 142, 241, 126
    @staticmethod
    def build_pdp_define(cid, apn="ims", apn_type=0x06, pdp_type=0x03):
        p = bytearray(Ril4.PDP_DEFINE_LEN)
        p[0] = 0x01; p[1] = cid & 0xff; p[2] = apn_type & 0xff
        a = apn.encode(); p[3:3 + len(a)] = a
        p[Ril4.PDP_PDPTYPE_OFF] = pdp_type & 0xff          # 3 = IPv4v6
        return bytes(p)
    @staticmethod
    def build_pdp_set(action, cid):
        p = bytearray(Ril4.PDP_SET_LEN)
        p[0] = action & 0xff; p[1] = cid & 0xff
        return bytes(p)

    def get_active_cid(self, default=1):
        """GPRS 0x0d/26 GET returns the active context id (1 byte). Used to target deactivate."""
        fr = self.txn(0x0D, 0x26, GET, timeout=2.0)
        return fr.payload[0] if fr and fr.payload else default

    def _collect(self, secs, main=None, sub=None):
        """Read frames for `secs`, return list; stash all into unsol too."""
        out, end = [], time.time() + secs
        while time.time() < end:
            r, _, _ = select.select([self.fd], [], [], max(0, end - time.time()))
            if not r:
                continue
            try:
                data = os.read(self.fd, 8192)
            except BlockingIOError:
                continue
            for fr in split_frames(data):
                self.unsol.append(fr)
                if (main is None or fr.main == main) and (sub is None or fr.sub == sub):
                    out.append(fr)
        return out

    def deactivate_pdp(self, cid):
        """Deactivate a context; harmless if it is not active."""
        self.send_raw(build(self._next_mseq(), 0x0D, 0x04, SET, self.build_pdp_set(PDP_DEACTIVATE, cid)))
        self._collect(PDP_DEACTIVATE_SETTLE_S)

    def activate_pdp(self, cid, apn, apn_type):
        """(Re)activate `cid` on `apn`: deactivate first, so whatever an earlier run left on the
        context does not matter. -> the 0x0d/09 data-call frames the modem pushed for this cid."""
        self.deactivate_pdp(cid)
        self.send_raw(build(self._next_mseq(), 0x0D, 0x01, SET, self.build_pdp_define(cid, apn, apn_type)))
        action = PDP_ACTIVATE_IMS if apn_type == APN_TYPE_IMS else PDP_ACTIVATE
        self.send_raw(build(self._next_mseq(), 0x0D, 0x04, SET, self.build_pdp_set(action, cid)))
        return [f for f in self._collect(PDP_ACTIVATE_WAIT_S, main=0x0D, sub=0x09) if f.raw[7] == cid]

    def enable_data(self):
        """GPRS data-enable (0x0d/34 SET [01 01]); an internet activate is ignored without it."""
        self.send_raw(build(self._next_mseq(), 0x0D, 0x34, SET, b"\x01\x01"))
        self._collect(DATA_ENABLE_SETTLE_S)

    def discover_pcscf(self, apn="ims", cid=IMS_CID, trigger=True):
        """Bring up the IMS PDN on `cid` so the modem pushes its data-call info (0x0d/09) carrying
        the network's PCO, then parse the P-CSCF. With trigger, the context is first deactivated, so
        whatever an earlier run left on it does not matter. local IP @10, P-CSCF @30/34."""
        def has_pcscf(f):    # other contexts (e.g. internet) push 0x0d/09 too, without P-CSCF
            return f.main == 0x0D and f.sub == 0x09 and f.length >= 38 and parse_data_call_addrs(f.raw)["pcscf"]
        found = self.activate_pdp(cid, apn, APN_TYPE_IMS) if trigger else self.unsol
        found = [f for f in found if has_pcscf(f)]
        if not found:
            return None
        addrs = parse_data_call_addrs(found[-1].raw)
        return {"local_ip": addrs["local_ip"], "pcscf": addrs["pcscf"], "cid": found[-1].raw[7],
                "raw_len": found[-1].length}

    @classmethod
    def open_active(cls, slots=(1, 0)):
        """Open the modem IPC device for whichever SIM slot answers (umts_ipcN). Generic across
        single/dual-SIM and slot. Env MODEM_SLOT=N forces one slot: with two SIMs inserted both
        answer, so only the caller knows which one to use. Returns (Ril4, slot) or raises."""
        forced = os.environ.get("MODEM_SLOT", "")
        if forced:
            if forced not in ("0", "1"):
                raise ValueError("MODEM_SLOT must be 0 or 1, got %r" % forced)
            slots = (int(forced),)
        last = None
        for s in slots:
            if not os.path.exists("/dev/umts_ipc%d" % s):
                continue
            try:
                r = cls.open_slot(s)
                if r.get_imei():                      # slot has a live modem/SIM
                    return r, s
                r.close()
            except OSError as e:
                last = e
        raise last or OSError("no umts_ipc device answered")

    def sim_apdu(self, apdu):
        """SEC_GSIM_ACCESS (0x05/06). Wrapper (reversed from capture): req payload = 00 <len> <ISO APDU>;
        resp payload = 00 <len> <card data + SW1 SW2>. APDU CLA carries the logical channel.
        Returns (data_without_SW, sw) and auto-handles 61xx GET RESPONSE / 6Cxx re-read."""
        def one(ap):
            fr = self.txn(0x05, 0x06, GET, bytes([0x00, len(ap)]) + ap, timeout=3.0)
            if not fr or len(fr.payload) < 4:
                return b"", 0
            b = fr.payload[2:]
            return b[:-2], (b[-2] << 8 | b[-1])
        data, sw = one(apdu)
        cla = apdu[0] & 0x03
        if (sw >> 8) == 0x61:
            data, sw = one(bytes([cla, 0xc0, 0x00, 0x00, sw & 0xff]))
        elif (sw >> 8) == 0x6c:
            data, sw = one(apdu[:4] + bytes([sw & 0xff]))
        return data, sw
    @staticmethod
    def _tlv(data, tag):
        i = 0
        while data and i + 1 < len(data):
            t, L = data[i], data[i + 1]
            if t == tag:
                return data[i + 2:i + 2 + L]
            i += 2 + L
        return None
    def _open_channel(self):
        data, sw = self.sim_apdu(bytes.fromhex("0070000001"))
        return (data[0] if data else 1) & 0x03
    def discover_usim_aid(self, cla):
        """Read EF_DIR (2F00 under MF) and return the USIM AID - no hardcode, any card."""
        self.sim_apdu(bytes([cla, 0xa4, 0x00, 0x0c, 0x02, 0x3f, 0x00, 0x00]))      # SELECT MF
        self.sim_apdu(bytes([cla, 0xa4, 0x00, 0x0c, 0x02, 0x2f, 0x00, 0x00]))      # SELECT EF_DIR
        for rec in range(1, 8):
            body, sw = self.sim_apdu(bytes([cla, 0xb2, rec, 0x04, 0x00]))
            if body and body[0] == 0x61:
                aid = self._tlv(self._tlv(body, 0x61), 0x4f)
                if aid and aid[:7] == bytes.fromhex("a0000000871002"):             # 3GPP USIM
                    return aid
        return None
    def get_msisdn(self):
        """Own number from EF_MSISDN (6F40) under ADF_USIM. Record = [alpha][len][ton/npi][BCD#10]...
        Often unprovisioned (returns None). Any USIM."""
        cla = self._open_channel()
        aid = self.discover_usim_aid(cla)
        if not aid:
            return None
        self.sim_apdu(bytes([cla, 0xa4, 0x04, 0x00, len(aid)]) + aid + b"\x00")
        _, sw = self.sim_apdu(bytes([cla, 0xa4, 0x00, 0x0c, 0x02, 0x6f, 0x40, 0x00]))
        if sw != 0x9000:
            return None
        body, sw = self.sim_apdu(bytes([cla, 0xb2, 0x01, 0x04, 0x00]))   # READ RECORD 1
        if len(body) < 14:
            return None
        alpha = len(body) - 14
        L, ton = body[alpha], body[alpha + 1]
        num = body[alpha + 2:alpha + 2 + max(0, L - 1)]
        digits = "".join("%x%x" % (b & 0xf, b >> 4) for b in num).replace("f", "")
        return (("+" if ton == 0x91 else "") + digits) if digits else None

    def send_sms(self, pdu, timeout=12.0):
        """SMS_SEND_MSG (0x04/01 EXEC). Frame = [domain=0][send-opt=0][msgRef][pduLen] + TPDU.
        Returns the modem's send-report frame(s) (submit-ack: msgRef + result/cause)."""
        mr = self._next_mseq()
        payload = bytes([0x00, 0x00, mr & 0xff, len(pdu)]) + pdu
        self.send_raw(build(self._next_mseq(), 0x04, 0x01, EXEC, payload))
        return self._collect(timeout, main=0x04)

    def get_imsi(self):
        """IMSI from the card, fully generic: open channel, discover USIM AID from EF_DIR,
        SELECT ADF_USIM, SELECT EF_IMSI(6F07), READ BINARY. Works on any USIM. -> 15-digit str."""
        cla = self._open_channel()
        aid = self.discover_usim_aid(cla)
        if not aid:
            return None
        self.sim_apdu(bytes([cla, 0xa4, 0x04, 0x00, len(aid)]) + aid + b"\x00")     # SELECT ADF_USIM
        self.sim_apdu(bytes([cla, 0xa4, 0x00, 0x0c, 0x02, 0x6f, 0x07, 0x00]))       # SELECT EF_IMSI
        body, sw = self.sim_apdu(bytes([cla, 0xb0, 0x00, 0x00, 0x09]))              # READ BINARY
        if len(body) >= 9 and body[0] == 0x08:
            s = "".join("%x%x" % (b & 0xf, b >> 4) for b in body[1:9])
            return s[1:16]
        return None

# ---- response parsers -------------------------------------------------------
GEN_MAIN, GEN_RES_SUB = 0x80, 0x01

def is_gen_res_for(fr, main, sub):
    """GEN_RES (0x80/01) answering a SET/EXEC: payload [main][sub][type][status]..."""
    return fr.main == GEN_MAIN and fr.sub == GEN_RES_SUB and fr.payload[:2] == bytes([main, sub])

def gen_res_status(fr):
    """Status byte of a GEN_RES (0x00 = ok), or None for any other frame."""
    if fr is None or fr.main != GEN_MAIN or len(fr.payload) < 4:
        return None
    return fr.payload[3]

def parse_serial(fr):
    p = fr.payload
    if len(p) < 2:
        return None
    return p[2:2 + p[1]].decode("ascii", "replace")

def parse_serving_network(fr):
    p = fr.payload
    digits, started = "", False
    for c in p[2:]:
        if 0x30 <= c <= 0x39:
            digits += chr(c); started = True
        elif started:
            break
    plmn = digits if digits else None
    return {"plmn": plmn, "mcc": plmn[:3] if plmn else None,
            "mnc": plmn[3:] if plmn else None, "raw": p.hex(" ")}

# 0x0d/09 data-call info, offsets into the raw frame (live: Three HK IPv4, Telstra IPv6).
# IPv6 order differs from IPv4: P-CSCF comes before DNS (matched to Android's LinkProperties).
DCI_V4_LOCAL, DCI_V4_PCSCF = 10, (30, 34)
DCI_V6_LOCAL, DCI_V6_PCSCF = 42, (58, 74)
DCI_V4_DNS, DCI_V6_DNS = (14, 18), (106, 122)

def _dci_v4(raw, off):
    a = raw[off:off + 4]
    return str(ipaddress.IPv4Address(a)) if len(a) == 4 and any(a) else None

def _dci_v6(raw, off):
    a = raw[off:off + 16]
    return str(ipaddress.IPv6Address(a)) if len(a) == 16 and any(a) else None

def parse_data_call_info(raw):
    """Both address families of a 0x0d/09 frame, for an internet bearer (may be dual-stack)."""
    return {"cid": raw[7],
            "v4": _dci_v4(raw, DCI_V4_LOCAL), "dns4": [d for d in (_dci_v4(raw, o) for o in DCI_V4_DNS) if d],
            "v6": _dci_v6(raw, DCI_V6_LOCAL), "dns6": [d for d in (_dci_v6(raw, o) for o in DCI_V6_DNS) if d]}

def parse_data_call_addrs(raw):
    """Local IP + P-CSCF list from a 0x0d/09 frame. IPv4 when the bearer has one, else IPv6."""
    v4 = lambda off: _dci_v4(raw, off)
    v6 = lambda off: _dci_v6(raw, off)
    local = v4(DCI_V4_LOCAL)
    if local:
        return {"local_ip": local, "pcscf": [p for p in map(v4, DCI_V4_PCSCF) if p]}
    return {"local_ip": v6(DCI_V6_LOCAL), "pcscf": [p for p in map(v6, DCI_V6_PCSCF) if p]}

# NET registration state (libsamsung-ipc net.h; live: 0x05 before attach, 0x02 on Telstra)
NET_SLOT_ANY = 0xff
NET_DOMAIN_CS, NET_DOMAIN_PS = 0x02, 0x03
NET_REG_NONE, NET_REG_HOME, NET_REG_SEARCHING = 0x01, 0x02, 0x03
NET_REG_EMERGENCY, NET_REG_UNKNOWN, NET_REG_ROAMING = 0x04, 0x05, 0x06
NET_RAT_LTE = 0x21

def parse_reg_state(p):
    """0x08/05 reply payload: [rat][domain][reg_state]..."""
    if not p or len(p) < 3:
        return None
    return {"rat": p[0], "domain": p[1], "reg_state": p[2]}

def parse_operator(p):
    """0x08/03 reply payload: [?][reg_state][rat][PLMN ascii, '#'-padded to 6]..."""
    if not p or len(p) < 9:
        return None
    plmn = p[3:9].decode("ascii", "replace").rstrip("#\x00")
    return {"reg_state": p[1], "rat": p[2], "plmn": plmn if plmn.isdigit() else None}

def parse_version(p):
    """0x0a/01 reply: NUL-padded strings (firmware, HW rev, ..., model, serial, chipset)."""
    runs = [m.decode("ascii") for m in re.findall(rb"[\x20-\x7e]{4,}", p or b"")]
    if not runs:
        return None
    return {"revision": runs[0],
            "hardware": next((r for r in runs if r.startswith("REV")), ""),
            "model": next((r for r in runs if r.startswith("SM-")), ""),
            "chipset": runs[-1]}

DISP_BARS_OFF, DISP_BARS_MAX = 10, 4   # DISP icon info: bars byte (decode unconfirmed, live value 4)

def parse_icon_bars(p):
    if not p or len(p) <= DISP_BARS_OFF:
        return None
    return min(p[DISP_BARS_OFF], DISP_BARS_MAX)

def swapped_bcd(b):
    """SIM BCD with nibbles swapped per byte, 0xF filler: 98 61 ... -> '8916...'."""
    return "".join("%x%x" % (x & 0xf, x >> 4) for x in b).rstrip("f")

# NET_REGIST (0x08/05, PS) reply offsets, live Telstra: ECI u32 LE @6, TAC u16 LE @11.
NETREG_ECI_OFF, NETREG_TAC_OFF = 6, 11

def lte_pani(netreg_payload, mcc, mnc):
    """P-Access-Network-Info for the serving LTE cell (TS 24.229 7.2A.4): PLMN + TAC(4 hex) + ECI(7 hex)."""
    p = netreg_payload or b""
    if len(p) < NETREG_TAC_OFF + 2:
        return None
    eci = int.from_bytes(p[NETREG_ECI_OFF:NETREG_ECI_OFF + 4], "little") & 0x0fffffff
    tac = int.from_bytes(p[NETREG_TAC_OFF:NETREG_TAC_OFF + 2], "little")
    if not eci:
        return None
    return "3GPP-E-UTRAN-FDD;utran-cell-id-3gpp=%s%s%04x%07x" % (mcc, mnc, tac, eci)

def parse_aka(fr):
    p = fr.payload
    if len(p) < 2:
        return None
    out = {"b0": p[0], "authType": p[1]}
    off = 2
    for lab in ("res", "ck", "ik", "kc"):
        if off >= len(p):
            break
        n = p[off]; off += 1
        out[lab] = p[off:off + n]; off += n
    return out
