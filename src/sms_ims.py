#!/usr/bin/env python3
"""SMSoIP (SMS over IMS) sender on top of the registered IMS dialog.

Architecture confirmed from THIS device's binaries, not a foreign stack:
  - libsec-ims.so `MessageMsgCreator::MakeSmsMessage(resip::SipMessage*, SendMessageData*)`
    builds a SIP MESSAGE whose body is `application/vnd.3gpp.sms` -> SMSoIP is AP-centric
    (the IMS SIP client wraps the SMS), riding the same IMS bearer we drive for REGISTER.
  - libsec-ril `decode_sms.md`: the SMS payload is the raw 3GPP TS 23.040 TPDU; the SMSC
    (service centre) address is carried separately, NOT prepended to the TPDU.
So on our native stack WE build the RP-DATA (3GPP TS 24.011 s7.3) wrapping an SMS-SUBMIT
TPDU (TS 23.040) and POST it as the MESSAGE body. RP/TPDU octet values below are the 3GPP
spec constants (ETSI TS 124 011 / 124 341), which is what libsec-ims emits.

RP message-type octets (TS 24.011 s8.2.2):
  RP-DATA  MS->network = 0x00   (what we send)
  RP-ACK   network->MS = 0x03   (submit report: SMSC accepted)
  RP-ERROR network->MS = 0x05   (+ RP-Cause)
"""
import re, socket, time
import sip

RP_DATA_MO  = 0x00
RP_DATA_MT  = 0x01
RP_ACK_MO   = 0x02
RP_ACK_MT   = 0x03
RP_ERROR_MT = 0x05
RP_SMMA_MO  = 0x06
RP_UD_IEI   = 0x41           # RP-User-Data IEI in RP-ACK (TS 24.011 s8.2.5.3)
DELIVER_REPORT_OK = b"\x00\x00"   # SMS-DELIVER-REPORT: MTI 0, no parameters (what Android sends)
# TS 23.038 GSM 7-bit default alphabet (basic table)
GSM7_BASIC = ("@\u00a3$\u00a5\u00e8\u00e9\u00f9\u00ec\u00f2\u00c7\n\u00d8\u00f8\r\u00c5\u00e5"
              "\u0394_\u03a6\u0393\u039b\u03a9\u03a0\u03a8\u03a3\u0398\u039e\x1b\u00c6\u00e6\u00df\u00c9"
              " !\"#\u00a4%&'()*+,-./0123456789:;<=>?"
              "\u00a1ABCDEFGHIJKLMNOPQRSTUVWXYZ\u00c4\u00d6\u00d1\u00dc\u00a7"
              "\u00bfabcdefghijklmnopqrstuvwxyz\u00e4\u00f6\u00f1\u00fc\u00e0")
SMS_CT = "application/vnd.3gpp.sms"


# ---------- TS 23.040 SMS-SUBMIT TPDU ----------

def gsm7_pack(text):
    out = bytearray(); bits = 0; val = 0
    for c in text:
        val |= (ord(c) & 0x7f) << bits; bits += 7
        while bits >= 8:
            out.append(val & 0xff); val >>= 8; bits -= 8
    if bits:
        out.append(val & 0xff)
    return len(text), bytes(out)

def _bcd_addr(digits):
    """Nibble-swapped BCD of a dial string, F-padded to an even length."""
    d = digits.lstrip("+")
    pad = d + ("F" if len(d) % 2 else "")
    return bytes((int(pad[i + 1], 16) << 4) | int(pad[i], 16) for i in range(0, len(pad), 2)), len(d)

def submit_tpdu(dest, text, srr=False, mr=0, pid=0x00, dcs=0x00):
    """SMS-SUBMIT (TS 23.040 s9.2.2.2). No VP (VPF=0). TP-DA international (0x91)."""
    bcd, ndigits = _bcd_addr(dest)
    fo = 0x01 | (0x20 if srr else 0)          # MTI=SUBMIT (+ status-report-request)
    udl, ud = gsm7_pack(text)
    return bytes([fo, mr & 0xff, ndigits, 0x91]) + bcd + bytes([pid, dcs, udl]) + ud


# ---------- TS 24.011 RP layer ----------

def rp_address(digits, ton=0x91):
    """RP address IE value: LV = [len][TON/NPI][BCD...]. Empty -> length 0."""
    if not digits:
        return b"\x00"
    bcd, _ = _bcd_addr(digits)
    val = bytes([ton]) + bcd
    return bytes([len(val)]) + val

def build_rp_data_mo(smsc, tpdu, mr=0):
    """RP-DATA (MS->network), TS 24.011 s7.3.1.1:
       [RP-MTI=0x00][RP-MR][RP-OA len=0][RP-DA = SMSC LV][RP-UD = len + TPDU]."""
    body = bytes([RP_DATA_MO, mr & 0xff])     # MTI + message reference
    body += b"\x00"                           # RP-Originator-Address: length only (MO)
    body += rp_address(smsc)                  # RP-Destination-Address: the SMSC
    body += bytes([len(tpdu)]) + tpdu         # RP-User-Data: LV (mandatory field -> no IEI)
    return body

def parse_rp_report(body):
    """Decode the network's RP response (submit report). -> dict."""
    if not body:
        return {"type": "empty"}
    mti, mr = body[0], (body[1] if len(body) > 1 else None)
    if mti == RP_ACK_MT:
        return {"type": "RP-ACK", "mr": mr, "ok": True, "raw": body.hex()}
    if mti == RP_ERROR_MT:
        # RP-Cause is an LV field: [len][cause...]
        cause = body[3] if len(body) > 3 else None
        return {"type": "RP-ERROR", "mr": mr, "ok": False, "cause": cause, "raw": body.hex()}
    return {"type": "other", "mti": mti, "mr": mr, "ok": None, "raw": body.hex()}


# ---------- MT: RP-DATA (network->MS) + SMS-DELIVER, and our RP-ACK ----------

def gsm7_unpack(data, count):
    bits = int.from_bytes(data, "little")
    return "".join(GSM7_BASIC[(bits >> (7 * i)) & 0x7f] for i in range(count))

def _bcd_digits(bcd):
    return "".join("%x%x" % (b & 0xf, b >> 4) for b in bcd).replace("f", "")

TON_MASK, TON_ALPHANUMERIC = 0x70, 0x50          # TS 23.040 s9.1.2.5 type-of-number

def decode_originator(toa, semi_octets, value):
    """TP-OA -> '+61...' / '1234' for numbers, or the sender name for an alphanumeric
    address (GSM 7-bit packed; the length counts semi-octets, 4 bits each)."""
    if toa & TON_MASK == TON_ALPHANUMERIC:
        return gsm7_unpack(value, semi_octets * 4 // 7)
    return ("+" if toa == 0x91 else "") + _bcd_digits(value)

def parse_deliver(tpdu):
    """SMS-DELIVER (TS 23.040 s9.2.2.1) -> {sender, text}. text None for UDH / unknown coding."""
    if not tpdu:
        return None
    if tpdu[0] & 0x03 != 0x00:                       # TP-MTI: 0 DELIVER, 2 STATUS-REPORT
        return {"sender": None, "text": None, "kind": "status-report" if tpdu[0] & 0x03 == 0x02 else "other"}
    if len(tpdu) < 4:
        return None
    fo, oa_digits, toa = tpdu[0], tpdu[1], tpdu[2]
    off = 3 + (oa_digits + 1) // 2
    if len(tpdu) < off + 10:
        return None
    sender = decode_originator(toa, oa_digits, tpdu[3:off])
    dcs, udl = tpdu[off + 1], tpdu[off + 9]
    ud = tpdu[off + 10:]
    text = None
    if not fo & 0x40 and dcs == 0x00:
        text = gsm7_unpack(ud, udl)
    elif not fo & 0x40 and dcs == 0x08:
        text = ud[:udl].decode("utf-16-be", "replace")
    return {"sender": sender, "text": text, "kind": "deliver"}

def parse_rp_data_mt(body):
    """RP-DATA network->MS: [MTI 01][MR][RP-OA LV][RP-DA LV][RP-UD LV] -> {mr, smsc, tpdu} or None."""
    if len(body) < 4 or body[0] != RP_DATA_MT:
        return None
    mr, off = body[1], 2
    oa = body[off + 1:off + 1 + body[off]]; off += 1 + body[off]
    off += 1 + body[off]                              # RP-DA (empty for MT)
    if off >= len(body):
        return None
    tpdu = body[off + 1:off + 1 + body[off]]
    return {"mr": mr, "smsc": "+" + _bcd_digits(oa[1:]) if oa else None, "tpdu": tpdu}

def build_rp_ack_mo(mr):
    """RP-ACK MS->network carrying a positive SMS-DELIVER-REPORT."""
    return bytes([RP_ACK_MO, mr, RP_UD_IEI, len(DELIVER_REPORT_OK)]) + DELIVER_REPORT_OK


# ---------- SIP MESSAGE (binary body) ----------

def _tok(n=12):
    import random
    return "".join(random.choice("0123456789abcdef") for _ in range(n))

def build_sip_message(from_aor, to_uri, local_ip, local_port, route, body,
                      call_id=None, cseq=1, pani=None, transport="UDP", extra_headers=()):
    """SIP MESSAGE (RFC 3428) carrying an application/vnd.3gpp.sms RP-DATA body (bytes).
    Returns bytes (ASCII headers + CRLFCRLF + binary body)."""
    branch = "z9hG4bK" + _tok()
    cid = call_id or (_tok(16) + "@" + local_ip)
    hdrs = ["MESSAGE %s SIP/2.0" % to_uri,
            "Via: SIP/2.0/%s %s;branch=%s;rport" % (transport, sip.hostport(local_ip, local_port), branch),
            "Max-Forwards: 70"]
    if route:
        hdrs.append("Route: " + (route if route.startswith("<") else "<%s>" % route))
    hdrs += [
        "From: <%s>;tag=%s" % (from_aor, _tok(8)),
        "To: <%s>" % to_uri,
        "Call-ID: " + cid,
        "CSeq: %d MESSAGE" % cseq,
        "P-Preferred-Identity: <%s>" % from_aor,
        'Request-Disposition: no-fork',
    ]
    if pani:
        hdrs.append("P-Access-Network-Info: " + pani)
    hdrs += list(extra_headers)
    hdrs += ["Content-Type: " + SMS_CT,
             "Content-Length: %d" % len(body), "", ""]
    return "\r\n".join(hdrs).encode("ascii") + body


# ---------- driver ----------

def parse_smsp_sca(body):
    """TP-Service-Centre-Address out of an EF_SMSP record (31.102 s4.2.27):
    tail = PI(1)+TP-DA(12)+TP-SCA(12)+PID(1)+DCS(1)+VP(1) = 28; alpha id precedes it."""
    if not body or len(body) < 28:
        return None
    alpha = len(body) - 28
    sca = body[alpha + 13: alpha + 25]            # the 12-byte TP-SCA field
    L = sca[0]
    if L == 0 or L == 0xff:
        return None
    ton = sca[1]; bcd = sca[2:2 + (L - 1)]
    digits = "".join("%x%x" % (b & 0xf, b >> 4) for b in bcd).replace("f", "")
    return (("+" if ton == 0x91 else "") + digits) if digits else None

def read_smsc(r):
    """SMSC from the card, discovered — EF_SMSP (6F42) lives under MF/DF_TELECOM(7F10)."""
    try:
        cla = r._open_channel()
        r.sim_apdu(bytes([cla, 0xa4, 0x00, 0x0c, 0x02, 0x3f, 0x00, 0x00]))   # SELECT MF
        r.sim_apdu(bytes([cla, 0xa4, 0x00, 0x0c, 0x02, 0x7f, 0x10, 0x00]))   # SELECT DF_TELECOM
        _, sw = r.sim_apdu(bytes([cla, 0xa4, 0x00, 0x0c, 0x02, 0x6f, 0x42, 0x00]))  # SELECT EF_SMSP
        if sw != 0x9000:
            print("  EF_SMSP select sw=0x%04x" % sw); return None
        for rec in range(1, 6):
            body, sw = r.sim_apdu(bytes([cla, 0xb2, rec, 0x04, 0x00]))        # READ RECORD rec
            if not body:
                continue
            print("  EF_SMSP rec%d (%dB): %s" % (rec, len(body), body.hex()))
            sca = parse_smsp_sca(body)
            if sca:
                return sca
        return None
    except Exception as e:
        print("  (EF_SMSP read:", repr(e), ")"); return None


class SMSoIP:
    """Sends one MO SMS over IMS on the registered bearer and waits for the submit report.
    `send` is a callable(bytes)->None; `recv` is callable(timeout)->(bytes or None)."""
    def __init__(self, from_aor, local_ip, local_port, route, send, recv, log=print, transport="UDP",
                 extra_headers=(), pani=None):
        self.from_aor, self.local_ip, self.local_port = from_aor, local_ip, local_port
        self.transport, self.extra_headers, self.pani = transport, extra_headers, pani
        self.route, self._send, self._recv, self.log = route, send, recv, log

    def submit_message(self, dest, text, smsc, to_uri=None, srr=False, mr=0):
        """The SIP MESSAGE carrying an SMS-SUBMIT (bytes), for an event-driven sender."""
        tpdu = submit_tpdu(dest, text, srr=srr, mr=mr)
        rp = build_rp_data_mo(smsc, tpdu, mr=mr)
        to_uri = to_uri or ("tel:" + smsc if smsc else "tel:" + dest.lstrip("+"))
        self.log("MESSAGE -> %s  (SMSC %s, dest %s)" % (to_uri, smsc, dest))
        self.log("  TPDU(%dB)=%s" % (len(tpdu), tpdu.hex()))
        self.log("  RP-DATA(%dB)=%s" % (len(rp), rp.hex()))
        return self._message(to_uri, rp)

    def send_sms(self, dest, text, smsc, to_uri=None, srr=False, mr=0, timeout=15.0):
        self._send(self.submit_message(dest, text, smsc, to_uri, srr, mr))
        res = {"report": None, "codes": [], "delivered": []}
        end = time.time() + timeout
        while time.time() < end and not res["report"]:
            data = self._recv(min(1.0, max(0.2, end - time.time())))
            if not data:
                continue
            if not data.startswith(b"SIP/2.0"):
                self._on_request(data, res)
            elif self._on_response(data, res) >= 300:
                break                                 # MESSAGE itself rejected
        res["submitted"] = any(c in (200, 202) for c in res["codes"])
        res["acked"] = bool(res["report"] and res["report"].get("ok"))
        return res

    def receive(self, seconds):
        """Answer inbound requests for `seconds`, acknowledging delivered SMS. -> list of SMS dicts."""
        res = {"report": None, "codes": [], "delivered": []}
        end = time.time() + seconds
        while time.time() < end:
            data = self._recv(min(1.0, max(0.2, end - time.time())))
            if not data:
                continue
            if data.startswith(b"SIP/2.0"):
                self._on_response(data, res)
            else:
                self._on_request(data, res)
        return res["delivered"]

    def _message(self, to_uri, body, extra=()):
        return build_sip_message(self.from_aor, to_uri, self.local_ip, self.local_port, self.route, body,
                                 pani=self.pani, transport=self.transport,
                                 extra_headers=list(self.extra_headers) + list(extra))

    def _on_response(self, data, res):
        head = data.split(b"\r\n", 1)[0].decode("ascii", "replace")
        m = re.match(r"SIP/2\.0 (\d{3})", head)
        code = int(m.group(1)) if m else 0
        res["codes"].append(code)
        self.log("  <- %s" % head)
        return code

    def _on_request(self, data, res):
        kind, value = self.handle_request(data)
        if kind == "report":
            res["report"] = value
        elif kind == "deliver":
            res["delivered"].append(value)

    def handle_request(self, data):
        """Answer one inbound request: 200, and an RP-ACK for a delivered SMS.
        -> ('deliver', sms dict) | ('report', submit report) | ('other', None)."""
        text = data.decode("latin-1")
        self._send(sip.build_response(text, 200, "OK").encode("latin-1"))
        if not sip.is_method(text, "MESSAGE"):
            self.log("  <= %s (answered 200)" % text.split(" ", 1)[0])
            return "other", None
        body = data.split(b"\r\n\r\n", 1)[1] if b"\r\n\r\n" in data else b""
        deliver = parse_rp_data_mt(body)
        if deliver is None:
            report = parse_rp_report(body)
            self.log("  <= submit report: %s" % report)
            return "report", report
        sms = parse_deliver(deliver["tpdu"]) or {"sender": None, "text": None}
        self.log("  <= SMS from %s: %r" % (sms["sender"], sms["text"]))
        self._ack_delivery(text, deliver["mr"])
        return "deliver", sms

    def _ack_delivery(self, request_text, mr):
        """RP-ACK goes to the gateway in P-Asserted-Identity (TS 24.341), tied by In-Reply-To."""
        identity = sip._hdr(request_text, "P-Asserted-Identity") or sip._hdr(request_text, "From") or ""
        gateway = re.search(r"<([^>]+)>", identity)
        if not gateway:
            self.log("  !! no gateway identity on the delivered SMS; cannot RP-ACK")
            return
        in_reply_to = "In-Reply-To: " + (sip._hdr(request_text, "Call-ID") or "")
        self._send(self._message(gateway.group(1), build_rp_ack_mo(mr), extra=[in_reply_to]))
        self.log("  => RP-ACK mr=%d to %s" % (mr, gateway.group(1)))
