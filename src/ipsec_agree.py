"""IMS IPsec security agreement (3GPP TS 33.203 s7, RFC 3329) on Linux XFRM via `ip xfrm`.
Builds our Security-Client offer, picks the P-CSCF's Security-Server choice, and produces the
4 transport-mode ESP SAs + policies (same shape Android installs on this phone)."""
import random

# Only what this kernel was checked to provide (/proc/crypto: authenc(hmac(sha1),cbc(aes))).
OFFER = [("hmac-sha-1-96", "aes-cbc")]
KERNEL_AUTH = {"hmac-sha-1-96": "hmac(sha1)"}
KERNEL_ENC = {"aes-cbc": "cbc(aes)"}
AUTH_TRUNC_BITS = 96
REPLAY_WINDOW = 32
SPI_MIN, SPI_MAX = 0x10000, 0x0fffffff
# Fresh UE port pair per registration: the P-CSCF keeps the old SAs for the old pair after we
# leave without de-registering, and a new REGISTER on the same pair went unanswered (seen live).
UE_PORT_MIN, UE_PORT_MAX = 20000, 59998     # port_c even, port_s = port_c + 1; clear of Android's 6100/6200
REQID_BASE = 0x7900                     # clear of Android's small reqids

class Endpoint:
    """One side's sec-agree parameters: SPIs and ports for its client and server roles."""
    def __init__(self, spi_c, spi_s, port_c, port_s):
        self.spi_c, self.spi_s, self.port_c, self.port_s = spi_c, spi_s, port_c, port_s

def new_ue_endpoint():
    spi_c = random.randint(SPI_MIN, SPI_MAX)
    spi_s = spi_c + 1 if spi_c < SPI_MAX else spi_c - 1
    port_c = random.randrange(UE_PORT_MIN, UE_PORT_MAX, 2)
    return Endpoint(spi_c, spi_s, port_c, port_c + 1)

def security_client(ue):
    common = "ipsec-3gpp;prot=esp;mod=trans;spi-c=%d;spi-s=%d;port-c=%d;port-s=%d" % (
        ue.spi_c, ue.spi_s, ue.port_c, ue.port_s)
    return ", ".join("%s;alg=%s;ealg=%s" % (common, alg, ealg) for alg, ealg in OFFER)

def _params(mechanism):
    out = {"mechanism": mechanism.split(";", 1)[0].strip().lower()}
    for part in mechanism.split(";")[1:]:
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip().lower()] = v.strip()
    return out

def choose(security_server):
    """Highest-q ipsec-3gpp entry we support -> (Endpoint, alg, ealg), or None."""
    usable = []
    for mechanism in security_server.split(","):
        p = _params(mechanism)
        alg, ealg = p.get("alg"), p.get("ealg", "null")
        if p["mechanism"] != "ipsec-3gpp" or (alg, ealg) not in OFFER:
            continue
        try:
            pcscf = Endpoint(int(p["spi-c"]), int(p["spi-s"]), int(p["port-c"]), int(p["port-s"]))
        except (KeyError, ValueError):
            continue
        usable.append((float(p.get("q", "0")), pcscf, alg, ealg))
    if not usable:
        return None
    _, pcscf, alg, ealg = max(usable, key=lambda u: u[0])
    return pcscf, alg, ealg

def _state(src, dst, spi, reqid, alg, ealg, ck, ik):
    # HMAC zero-pads the key, so the 16-byte IK equals TS 33.203's IK||32 zero bits.
    return ["ip", "xfrm", "state", "add", "src", src, "dst", dst, "proto", "esp", "spi", "0x%08x" % spi,
            "reqid", str(reqid), "mode", "transport", "replay-window", str(REPLAY_WINDOW),
            "auth-trunc", KERNEL_AUTH[alg], "0x" + ik.hex(), str(AUTH_TRUNC_BITS),
            "enc", KERNEL_ENC[ealg], "0x" + ck.hex()]

def _policy(action, src, dst, sport, dport, direction, reqid=None):
    plen = "128" if ":" in src else "32"
    cmd = ["ip", "xfrm", "policy", action, "src", "%s/%s" % (src, plen), "dst", "%s/%s" % (dst, plen),
           "sport", str(sport), "dport", str(dport), "dir", direction]
    if reqid is not None:
        cmd += ["tmpl", "proto", "esp", "mode", "transport", "reqid", str(reqid)]
    return cmd

def xfrm_commands(ue_ip, pcscf_ip, ue, pcscf, alg, ealg, ck, ik):
    """-> (setup, teardown) lists of argv. Inbound SAs carry the SPIs we chose, outbound the P-CSCF's."""
    flows = [  # (src, dst, sport, dport, spi, direction)
        (ue_ip, pcscf_ip, ue.port_c, pcscf.port_s, pcscf.spi_s, "out"),
        (pcscf_ip, ue_ip, pcscf.port_s, ue.port_c, ue.spi_c, "in"),
        (pcscf_ip, ue_ip, pcscf.port_c, ue.port_s, ue.spi_s, "in"),
        (ue_ip, pcscf_ip, ue.port_s, pcscf.port_c, pcscf.spi_c, "out"),
    ]
    setup, teardown = [], []
    for i, (src, dst, sport, dport, spi, direction) in enumerate(flows):
        reqid = REQID_BASE + i
        setup.append(_state(src, dst, spi, reqid, alg, ealg, ck, ik))
        setup.append(_policy("add", src, dst, sport, dport, direction, reqid))
        teardown.append(_policy("delete", src, dst, sport, dport, direction))
        teardown.append(["ip", "xfrm", "state", "delete", "src", src, "dst", dst,
                         "proto", "esp", "spi", "0x%08x" % spi])
    return setup, teardown
