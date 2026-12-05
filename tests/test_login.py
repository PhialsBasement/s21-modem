#!/usr/bin/env python3
"""Offline end-to-end validation of the VoLTE login stack (ims_aka + sip + volte_login)
with a mock P-CSCF and a mock USIM. Proves the dynamic challenge->card->digest->verify loop."""
import sys, base64, hashlib
import ims_aka, sip, volte_login

ok = 0; fail = 0
def check(name, cond, detail=""):
    global ok, fail
    if cond: ok += 1; print("  PASS", name)
    else: fail += 1; print("  FAIL", name, "::", detail)

# 1) digest engine vs the RFC 2617 published vector
print("== RFC 2617 digest vector ==")
r = ims_aka.digest_response("Mufasa", "testrealm@host.com", "Circle Of Life",
                            "GET", "/dir/index.html", "dcd98b7102dd2f0e8b11d0f600bfb0c093",
                            nc="00000001", cnonce="0a4f113b", qop="auth")
check("response == 6629fae49393a05397450978507c4ef1", r == "6629fae49393a05397450978507c4ef1", r)

# 2) nonce decode (RFC 3310)
print("== AKA nonce decode ==")
rand = bytes(range(16)); autn = bytes(range(0x80, 0x90)); srv = b"\xaa\xbb"
nonce = base64.b64encode(rand + autn + srv).decode()
dr, da, ds = ims_aka.parse_nonce(nonce)
check("RAND/AUTN/server split", dr == rand and da == autn and ds == srv)

# 3) identities (3GPP TS 23.003)
print("== identity derivation ==")
ids = volte_login.derive_identities("440110123456789", "440", "11")
check("home domain", ids["home"] == "ims.mnc011.mcc440.3gppnetwork.org", ids["home"])
check("impu", ids["impu"] == "sip:440110123456789@ims.mnc011.mcc440.3gppnetwork.org", ids["impu"])

# 4) SIP message plumbing
print("== SIP REGISTER build/parse ==")
d = sip.new_dialog(ids["impu"], ids["home"], "10.100.152.5", 5060)
reg = sip.build_register(d, 600000)
check("has REGISTER line", reg.startswith("REGISTER sip:" + ids["home"]))
for h in ("Via:", "From:", "To:", "Call-ID:", "CSeq: 1 REGISTER", "Contact:", "Expires:"):
    check("header " + h, h in reg)
resp401 = ("SIP/2.0 401 Unauthorized\r\nWWW-Authenticate: Digest realm=\"%s\", "
           "nonce=\"%s\", algorithm=AKAv1-MD5, qop=\"auth\"\r\n\r\n" % (ids["home"], nonce))
pr = sip.parse_response(resp401)
check("parse 401", pr["code"] == 401)
chal = sip.parse_www_authenticate(pr["headers"]["www-authenticate"][0])
check("challenge nonce", chal["nonce"] == nonce and chal["algorithm"] == "AKAv1-MD5")

# 5) end-to-end: mock USIM + mock P-CSCF, full dynamic loop
print("== end-to-end REGISTER -> 401 -> USIM AKA -> authed REGISTER -> 200 ==")
def card_aka(rand, autn):
    seed = hashlib.sha256(b"KiCARD" + rand + autn).digest()
    return seed[:8], seed[8:24], seed[24:40], seed[40:48]   # res, ck, ik, kc

class MockRil:
    def uicc_aka(self, rand, autn, auth_type=2):
        res, ck, ik, kc = card_aka(rand, autn)
        return {"b0": 0x02, "authType": auth_type, "res": res, "ck": ck, "ik": ik, "kc": kc}

class MockPCSCF:
    def __init__(self, home, rand, autn):
        self.home, self.rand, self.autn, self.n = home, rand, autn, 0
    def sendrecv(self, msg):
        self.n += 1
        # initial REGISTER (no Authorization, or empty response=) -> challenge with 401
        if "Authorization:" not in msg or 'response=""' in msg:
            nc = base64.b64encode(self.rand + self.autn).decode()
            return ("SIP/2.0 401 Unauthorized\r\nWWW-Authenticate: Digest realm=\"%s\", "
                    "nonce=\"%s\", algorithm=AKAv1-MD5, qop=\"auth\"\r\n\r\n" % (self.home, nc))
        auth = [l for l in msg.split("\r\n") if l.startswith("Authorization:")][0]
        a = sip.parse_www_authenticate(auth.split(":", 1)[1])
        res, _, _, _ = card_aka(self.rand, self.autn)             # server-side: same card secret
        expect = ims_aka.digest_response(a["username"], a["realm"], res, "REGISTER",
                                         a["uri"], a["nonce"], a["nc"], a["cnonce"], a.get("qop", "auth"))
        if expect == a["response"]:
            return "SIP/2.0 200 OK\r\n\r\n"
        return "SIP/2.0 403 Forbidden\r\n\r\n"

cfg = volte_login.Config(imsi="440110123456789", mcc="440", mnc="11",
                         pcscf="10.5.236.174", local_ip="10.100.152.5")
rand2, autn2 = bytes(range(16, 32)), bytes(range(0x90, 0xA0))
login = volte_login.VoLTELogin(MockRil(), cfg, transport=MockPCSCF(cfg.home, rand2, autn2),
                               log=lambda *a: None)
success = login.login()
check("IMS registration SUCCESS (dynamic digest verified by server)", success is True)

# tamper check: wrong card secret must fail
class BadRil(MockRil):
    def uicc_aka(self, rand, autn, auth_type=2):
        k = super().uicc_aka(rand, autn); k["res"] = b"\x00" * 8; return k
login2 = volte_login.VoLTELogin(BadRil(), cfg, transport=MockPCSCF(cfg.home, rand2, autn2), log=lambda *a: None)
check("wrong RES -> registration FAILS", login2.login() is False)

print("\n%d passed, %d failed" % (ok, fail))
sys.exit(1 if fail else 0)
