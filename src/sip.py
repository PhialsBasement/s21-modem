#!/usr/bin/env python3
"""Minimal SIP for IMS REGISTER. Enough to register against a P-CSCF: build REGISTER
(with/without Authorization), parse the response line + headers, parse WWW-Authenticate."""
import re, random, uuid

def _token(n=10):
    return "".join(random.choice("0123456789abcdef") for _ in range(n))

def hostport(ip, port):
    """SIP host:port; IPv6 literals need brackets (RFC 3261 s25.1)."""
    return ("[%s]:%d" if ":" in ip else "%s:%d") % (ip, port)

MMTEL_ICSI = "urn%3Aurn-7%3A3gpp-service.ims.icsi.mmtel"
ALLOW = "INVITE, ACK, OPTIONS, CANCEL, BYE, UPDATE, INFO, REFER, NOTIFY, MESSAGE, PRACK"

def imei_instance(imei):
    """RFC 7254 instance id from the modem's IMEI digits: urn:gsma:imei:TAC(8)-SNR(6)-0."""
    digits = "".join(c for c in (imei or "") if c.isdigit())
    if len(digits) < 14:
        return None
    return "urn:gsma:imei:%s-%s-0" % (digits[:8], digits[8:14])

def new_dialog(impu, home_domain, local_ip, local_port, instance=None, transport="UDP", user_agent=None):
    return {
        "user_agent": user_agent,
        "impu": impu, "home": home_domain, "ip": local_ip, "port": local_port, "transport": transport,
        "call_id": _token(16) + "@" + local_ip,
        "from_tag": _token(8),
        "cseq": 0,
        "instance": instance or ("urn:gsma:imei:" + _token(15)),
    }

def build_register(d, expires=600000, auth=None, impi=None, sec_client=None, contact_star=False,
                   sec_verify=None, pani=None):
    d["cseq"] += 1
    branch = "z9hG4bK" + _token(12)
    uri = "sip:" + d["home"]
    user = d["impu"][4:] if d["impu"].startswith("sip:") else d["impu"]
    contact = "Contact: *" if contact_star else (
        'Contact: <sip:%s@%s>;+sip.instance="<%s>";+g.3gpp.icsi-ref="%s";+g.3gpp.smsip;expires=%d' % (
            user.split("@")[0], hostport(d["ip"], d["port"]), d["instance"], MMTEL_ICSI, expires))
    lines = [
        "REGISTER %s SIP/2.0" % uri,
        "Via: SIP/2.0/%s %s;branch=%s;rport" % (d["transport"], hostport(d["ip"], d["port"]), branch),
        "Max-Forwards: 70",
        "From: <sip:%s>;tag=%s" % (user, d["from_tag"]),
        "To: <sip:%s>" % user,
        "Call-ID: %s" % d["call_id"],
        "CSeq: %d REGISTER" % d["cseq"],
        contact,
        "Allow: " + ALLOW,
        "Supported: path, gruu, sec-agree",
        "Expires: %d" % expires,
    ]
    if d.get("user_agent"):
        lines.append("User-Agent: " + d["user_agent"])
    # IMS: initial REGISTER carries an (empty) Authorization naming the IMPI
    if auth:
        lines.append("Authorization: " + auth)
    elif impi:
        lines.append('Authorization: Digest username="%s", realm="%s", nonce="", uri="%s", '
                     'response="", algorithm=AKAv1-MD5' % (impi, d["home"], uri))
    if sec_client:
        lines += ["Security-Client: " + sec_client, "Require: sec-agree", "Proxy-Require: sec-agree"]
    if sec_verify:      # RFC 3329: echo the server's Security-Server on the protected REGISTER
        lines.append("Security-Verify: " + sec_verify)
    if pani:            # TS 24.229: only on integrity-protected requests
        lines.append("P-Access-Network-Info: " + pani)
    lines += ["Content-Length: 0", "", ""]
    return "\r\n".join(lines)

_STATUS = re.compile(r"^SIP/2\.0 (\d{3}) (.*)$")

def parse_response(text):
    lines = text.replace("\r\n", "\n").split("\n")
    m = _STATUS.match(lines[0]) if lines else None
    code = int(m.group(1)) if m else None
    reason = m.group(2) if m else ""
    headers = {}
    for ln in lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            headers.setdefault(k.strip().lower(), []).append(v.strip())
    return {"code": code, "reason": reason, "headers": headers}

def assoc_sip_uri(reg_200):
    """The network-assigned public identity (sip: AOR) from the 200 OK P-Associated-URI."""
    v = _hdr(reg_200 or "", "P-Associated-URI") or ""
    m = re.search(r"<(sip:[^>]+)>", v)
    return m.group(1) if m else None

def build_subscribe(d, expires=600000, event="reg", route=None, aor=None, extra_headers=()):
    """SUBSCRIBE to our own registration-state event (RFC 3680). aor must be the registered
    public identity (from P-Associated-URI) or the P-CSCF returns 403."""
    d["cseq"] += 1
    branch = "z9hG4bK" + _token(12)
    user = d["impu"][4:] if d["impu"].startswith("sip:") else d["impu"]
    target = aor or ("sip:" + user)
    lines = [
        "SUBSCRIBE %s SIP/2.0" % target,
        "Via: SIP/2.0/%s %s;branch=%s;rport" % (d["transport"], hostport(d["ip"], d["port"]), branch),
        "Max-Forwards: 70",
        ("Route: %s" % route) if route else None,
        "From: <%s>;tag=%s" % (target, d["from_tag"]),
        "To: <%s>" % target,
        "P-Preferred-Identity: <%s>" % target,
        "Call-ID: %s" % (d["call_id"] + ".sub"),
        "CSeq: %d SUBSCRIBE" % d["cseq"],
        "Event: %s" % event,
        "Expires: %d" % expires,
        "Accept: application/reginfo+xml",
        "Contact: <sip:%s@%s>" % (user.split("@")[0], hostport(d["ip"], d["port"])),
    ] + list(extra_headers) + [                    # e.g. sec-agree Security-Verify on a protected session
        "Content-Length: 0", "", "",
    ]
    return "\r\n".join(l for l in lines if l is not None)

def _hdr(text, name):
    for ln in text.replace("\r\n", "\n").split("\n"):
        if ln.lower().startswith(name.lower() + ":"):
            return ln.split(":", 1)[1].strip()
    return None

def _all_hdr(text, name):
    """Every value of header `name` (one per line, in order)."""
    out = []
    for ln in text.replace("\r\n", "\n").split("\n"):
        if not ln:
            break                                  # end of headers
        if ln.lower().startswith(name.lower() + ":"):
            out.append(ln.split(":", 1)[1].strip())
    return out

def build_response(req_text, code=200, reason="OK", to_tag=None, extra_headers=(), body="",
                   content_type="application/sdp"):
    """Response to an inbound request: every Via in order (RFC 3261 s8.2.6.2), From, To with
    our tag, Call-ID, CSeq, then extra headers and an optional body."""
    lines = ["SIP/2.0 %d %s" % (code, reason)]
    lines += ["Via: " + v for v in _all_hdr(req_text, "Via")]
    for h in ("From", "To", "Call-ID", "CSeq"):
        v = _hdr(req_text, h)
        if v is None:
            continue
        if h == "To" and ";tag=" not in v:
            v += ";tag=" + (to_tag or _token(8))   # s8.2.6.2: the UAS adds a To tag
        lines.append("%s: %s" % (h, v))
    lines += list(extra_headers)
    if body:
        lines.append("Content-Type: " + content_type)
    lines += ["Content-Length: %d" % len(body.encode("latin-1")), "", ""]
    return "\r\n".join(lines) + body

def parse_reginfo(text):
    """Pull registration state(s) from a NOTIFY's reginfo+xml body. -> list of (aor, state, contact_state)."""
    body = text.split("\r\n\r\n", 1)[1] if "\r\n\r\n" in text else ""
    out = []
    for m in re.finditer(r'<registration[^>]*\baor="([^"]*)"[^>]*\bstate="([^"]*)"', body):
        aor, st = m.group(1), m.group(2)
        cm = re.search(r'<contact[^>]*\bstate="([^"]*)"', body)
        out.append((aor, st, cm.group(1) if cm else ""))
    if not out:  # some stacks put state on <contact> with event=
        for m in re.finditer(r'<contact[^>]*\bstate="([^"]*)"[^>]*(?:event="([^"]*)")?', body):
            out.append(("", m.group(1), m.group(2) or ""))
    return out

def is_method(text, method):
    return text.split(" ", 1)[0].upper() == method.upper()

def parse_www_authenticate(value):
    """'Digest realm="x", nonce="y", algorithm=AKAv1-MD5, qop="auth"' -> dict."""
    v = value
    if v.lower().startswith("digest"):
        v = v[6:].strip()
    out = {}
    for m in re.finditer(r'(\w+)\s*=\s*(?:"([^"]*)"|([^,]+))', v):
        out[m.group(1).lower()] = (m.group(2) if m.group(2) is not None else m.group(3)).strip()
    return out
