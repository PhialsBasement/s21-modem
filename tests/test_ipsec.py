#!/usr/bin/env python3
"""Offline checks for IPsec sec-agree + SIP over TCP (no device). Fixtures from the live Telstra
capture of 2026-12-04 (401 Security-Server, Android's installed XFRM SAs)."""
import base64, socket, sys, threading
sys.path.insert(0, ".")
import ipsec_agree, sip, sip_tcp
from ims_register_ipsec import SecureRegistration

passed = failed = 0
def check(name, cond, detail=""):
    global passed, failed
    if cond: passed += 1; print("  PASS", name)
    else: failed += 1; print("  FAIL", name, detail)

# Telstra's live 401 Security-Server (2026-12-04).
TELSTRA_SERVER = ("ipsec-3gpp;q=0.5;alg=hmac-sha-1-96;prot=esp;mod=trans;ealg=aes-cbc;"
                  "spi-c=2046292506;spi-s=3765412961;port-c=10101;port-s=10100")

print("== Security-Client offer ==")
ue = ipsec_agree.Endpoint(spi_c=1000, spi_s=1001, port_c=7900, port_s=7901)
offer = ipsec_agree.security_client(ue)
check("offer carries our SPIs/ports + sha1/aes",
      offer == "ipsec-3gpp;prot=esp;mod=trans;spi-c=1000;spi-s=1001;port-c=7900;port-s=7901;"
               "alg=hmac-sha-1-96;ealg=aes-cbc", offer)

print("== choose() on Telstra's real Security-Server ==")
pcscf, alg, ealg = ipsec_agree.choose(TELSTRA_SERVER)
check("P-CSCF SPIs", (pcscf.spi_c, pcscf.spi_s) == (2046292506, 3765412961))
check("P-CSCF ports", (pcscf.port_c, pcscf.port_s) == (10101, 10100))
check("algorithms", (alg, ealg) == ("hmac-sha-1-96", "aes-cbc"))
check("unsupported-only offer rejected",
      ipsec_agree.choose(TELSTRA_SERVER.replace("aes-cbc", "des-ede3-cbc")) is None)

print("== XFRM layout matches what Android installed (ports/SPI direction) ==")
ue_ip, pcscf_ip = "2001:db8::1", "2001:db8::2"
ck, ik = bytes(range(16)), bytes(range(16, 32))
setup, teardown = ipsec_agree.xfrm_commands(ue_ip, pcscf_ip, ue, pcscf, alg, ealg, ck, ik)
policies = [c for c in setup if c[2] == "policy"]
states = [c for c in setup if c[2] == "state"]
def field(cmd, key): return cmd[cmd.index(key) + 1]
out_c = next(p for p in policies if field(p, "sport") == "7900")
check("UE client port -> P-CSCF server port is outbound", field(out_c, "dport") == "10100" and field(out_c, "dir") == "out")
check("outbound SA to port-s uses P-CSCF spi-s",
      any(field(s, "src") == ue_ip and field(s, "spi") == "0x%08x" % 3765412961 for s in states))
check("inbound SAs use our own SPIs",
      {field(s, "spi") for s in states if field(s, "src") == pcscf_ip} == {"0x%08x" % 1000, "0x%08x" % 1001})
check("IK is the HMAC key, CK the AES key",
      "0x" + ik.hex() in states[0] and "0x" + ck.hex() in states[0] and "hmac(sha1)" in states[0])
check("4 SAs + 4 policies, all torn down", len(states) == 4 and len(policies) == 4 and len(teardown) == 8)

print("== TCP framing ==")
two = (b"SIP/2.0 401 X\r\nContent-Length: 3\r\n\r\nabc"
       b"\r\n\r\nMESSAGE sip:a SIP/2.0\r\nl: 0\r\n\r\nSIP/2.0 200")
msgs, rest = sip_tcp.split_messages(two)
check("two framed messages + partial tail", len(msgs) == 2 and msgs[0].endswith(b"abc") and rest == b"SIP/2.0 200", (msgs, rest))

print("== end to end vs loopback mock P-CSCF: 401 -> AKA -> SAs -> protected REGISTER -> 200 ==")
class FakeUsim:
    def uicc_aka(self, rand, autn, auth_type=2):
        return {"b0": 2, "res": b"\x11" * 8, "ck": ck, "ik": ik}
nonce = base64.b64encode(bytes(32)).decode()

def listener():
    s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("::1", 0)); s.listen(1); return s
unprotected, protected = listener(), listener()
seen = {}

def serve_one(sock, key, reply):
    conn, _ = sock.accept()
    data = b""
    while b"\r\n\r\n" not in data:
        data += conn.recv(65535)
    seen[key] = data.decode()          # record before replying: the client checks right after
    conn.sendall(reply(seen[key]).encode())
    return conn

def mock_pcscf():
    server = TELSTRA_SERVER.replace("port-s=10100", "port-s=%d" % protected.getsockname()[1])
    seen["server"] = server
    def challenge(req):
        return ("SIP/2.0 401 Unauthorized\r\n%s\r\nSecurity-Server: %s\r\n"
                'WWW-Authenticate: Digest realm="ims.test",nonce="%s",algorithm=AKAv1-MD5,qop="auth"\r\n'
                "Content-Length: 0\r\n\r\n" % ("Via: " + sip._hdr(req, "Via"), server, nonce))
    c1 = serve_one(unprotected, "first", challenge)
    c2 = serve_one(protected, "second", lambda req: "SIP/2.0 200 OK\r\nContent-Length: 0\r\n\r\n")
    c1.close(); c2.close()

threading.Thread(target=mock_pcscf, daemon=True).start()
ran = []
reg = SecureRegistration(FakeUsim(), "impi@ims.test", "sip:impi@ims.test", "ims.test", "::1", "::1",
                         pcscf_port=unprotected.getsockname()[1], log=lambda *a: None, run=ran.append)
ok = reg.register()
check("registered (200 on the protected port)", ok and reg.reg_200.startswith("SIP/2.0 200"))
check("first REGISTER offers Security-Client, no Security-Verify",
      "Security-Client:" in seen["first"] and "Security-Verify" not in seen["first"])
check("protected REGISTER echoes Security-Server as Security-Verify",
      "Security-Verify: %s" % seen["server"] in seen["second"])
check("protected REGISTER is digest-AKA with qop=auth",
      "qop=auth" in seen["second"] and 'response="' in seen["second"] and 'response=""' not in seen["second"])
check("all 8 XFRM setup commands run before the protected REGISTER", len(ran) == 8)
check("later requests carry Security-Verify + sec-agree",
      "Security-Verify: %s" % seen["server"] in reg.request_headers and "Proxy-Require: sec-agree" in reg.request_headers)
check("preloaded Route targets the protected port", reg.pcscf_route == "<sip:[::1]:%d;lr>" % protected.getsockname()[1])
check("no PANI unless configured", "P-Access-Network-Info" not in seen["second"])
check("REGISTER Via names TCP and our protected server port",
      "Via: SIP/2.0/TCP [::1]:%d;" % reg.local_port in seen["second"], sip._hdr(seen["second"], "Via"))

print("== UE port pair is fresh per registration (P-CSCF keeps the old pair's SAs) ==")
REGISTRATIONS = 20
endpoints = [ipsec_agree.new_ue_endpoint() for _ in range(REGISTRATIONS)]
check("port_s = port_c + 1, port_c even, inside the range",
      all(e.port_s == e.port_c + 1 and e.port_c % 2 == 0 and
          ipsec_agree.UE_PORT_MIN <= e.port_c <= ipsec_agree.UE_PORT_MAX for e in endpoints))
check("pairs differ across registrations", len({e.port_c for e in endpoints}) > 1)
import sms_ims
message = sms_ims.build_sip_message("sip:a@b", "tel:+61418706700", "::1", 7901, None, b"\x00", transport="TCP")
check("SMS MESSAGE Via names TCP", b"Via: SIP/2.0/TCP [::1]:7901;" in message)

print("== deregister: Contact: *, Expires: 0, protected, next digest nc ==")
class RecordingTransport:
    def __init__(self, reply=None, error=None):
        self.sent, self.reply, self.error = [], reply, error
    def sendrecv(self, text):
        self.sent.append(text)
        if self.error:
            raise self.error
        return self.reply
    def close(self):
        pass
real_transport = reg.transport
reg.transport = RecordingTransport(reply="SIP/2.0 200 OK\r\nContent-Length: 0\r\n\r\n")
reg.deregister()
dereg = reg.transport.sent[0] if reg.transport.sent else ""
check("one de-REGISTER sent", len(reg.transport.sent) == 1, len(reg.transport.sent))
check("removes every binding: Contact: * and Expires: 0",
      "\r\nContact: *\r\n" in dereg and "\r\nExpires: 0\r\n" in dereg, dereg)
check("carries Security-Verify (protected request)", "Security-Verify: %s" % seen["server"] in dereg)
check("digest nonce count advanced to 2", "nc=00000002" in dereg, sip._hdr(dereg, "Authorization"))
check("same Call-ID as the registration", sip._hdr(dereg, "Call-ID") == sip._hdr(seen["second"], "Call-ID"))
reg.transport.sent.clear(); reg.deregister()
check("a second deregister sends nothing", reg.transport.sent == [])

print("== deregister never raises on a dead connection ==")
reg.reg_200 = "SIP/2.0 200 OK\r\n\r\n"
reg.transport = RecordingTransport(error=TimeoutError("no final SIP response"))
try:
    reg.deregister(); raised = None
except Exception as err:
    raised = err
check("TimeoutError on teardown is swallowed", raised is None, raised)
reg.transport = real_transport
reg.teardown_cmds = []        # nothing real was installed
reg.close()

print("\n%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
