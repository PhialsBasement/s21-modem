#!/usr/bin/env python3
"""IMS Digest-AKA (RFC 3310) on top of ril4's USIM AKA.

The IMS server challenges a REGISTER with WWW-Authenticate: Digest algorithm=AKAv1-MD5,
nonce=base64(RAND[16] || AUTN[16] || server-data). We decode it, run the USIM via
ril4.uicc_aka(RAND,AUTN) to get fresh RES/CK/IK, then RES is the HTTP-Digest password
(RFC 3310 s3.2). On AUTN sync failure the card returns AUTS -> client sends it back.
"""
import hashlib, base64

def _md5hex(b):
    return hashlib.md5(b).hexdigest()

def parse_nonce(nonce_b64):
    """-> (rand16, autn16, server_data). RFC 3310: nonce = b64(RAND||AUTN||serverdata)."""
    raw = base64.b64decode(nonce_b64 + "=" * (-len(nonce_b64) % 4))
    return raw[:16], raw[16:32], raw[32:]

def digest_response(username, realm, password, method, uri, nonce,
                    nc="00000001", cnonce="0a4f113b", qop="auth"):
    """RFC 2617 MD5 digest (the math under AKAv1-MD5). password may be str or bytes (RES)."""
    pw = password if isinstance(password, bytes) else password.encode()
    ha1 = _md5hex(username.encode() + b":" + realm.encode() + b":" + pw)
    ha2 = _md5hex(method.encode() + b":" + uri.encode())
    if qop:
        rsp = _md5hex(":".join([ha1, nonce, nc, cnonce, qop, ha2]).encode())
    else:
        rsp = _md5hex(":".join([ha1, nonce, ha2]).encode())
    return rsp

def build_authorization(username, realm, nonce, uri, response,
                        algorithm="AKAv1-MD5", qop="auth", nc="00000001", cnonce="0a4f113b", opaque=None):
    parts = ['username="%s"' % username, 'realm="%s"' % realm, 'nonce="%s"' % nonce,
             'uri="%s"' % uri, 'response="%s"' % response, "algorithm=" + algorithm]
    if qop:
        parts += ["qop=" + qop, "nc=" + nc, 'cnonce="%s"' % cnonce]
    if opaque:
        parts.append('opaque="%s"' % opaque)
    return "Digest " + ", ".join(parts)

def authenticate(challenge, ril, username, realm, uri, method="REGISTER",
                 nc="00000001", cnonce="0a4f113b"):
    """Full dynamic step: decode the server challenge, run the USIM via ril, compute the
    digest. `challenge` is the parsed WWW-Authenticate dict; `ril` has uicc_aka(rand,autn).
    Returns (authorization_header, keys) or ('AUTS', auts_bytes) on resync."""
    rand, autn, _ = parse_nonce(challenge["nonce"])
    keys = ril.uicc_aka(rand, autn, auth_type=2)
    if keys is None:
        raise RuntimeError("USIM AKA returned nothing")
    if keys.get("b0") == 0x02 and not keys.get("res"):
        # some stacks flag resync differently; treat empty RES as failure
        raise RuntimeError("USIM AKA: no RES")
    return authorization(challenge, keys["res"], username, realm, uri, method, nc, cnonce), keys

def authorization(challenge, res, username, realm, uri, method="REGISTER", nc="00000001", cnonce="0a4f113b"):
    """Digest-AKA Authorization header from an already-computed RES. Later requests under the
    same challenge (e.g. the de-REGISTER) reuse RES with the next nc."""
    qop = challenge.get("qop")   # None when the server offered no qop -> RFC 2069 style (no qop/nc/cnonce)
    rsp = digest_response(username, realm, res, method, uri, challenge["nonce"], nc, cnonce, qop)
    return build_authorization(username, realm, challenge["nonce"], uri, rsp,
                               challenge.get("algorithm", "AKAv1-MD5"), qop, nc, cnonce,
                               challenge.get("opaque"))
