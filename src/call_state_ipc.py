"""Call-state messages Android's RIL/IMS stack sends the modem around VoLTE calls
(reversed from libsec-ril.so / libsec-ims, re/audio/re/spec-ril-calls.md):
  16/08 SET          IMS_REGI: IMS registered (and for what), after every REGISTER 200 OK
  16/09 SET [01 00]  IMS_ENGINE on: the modem's IMS voice engine is in use (sent at registration)
  02/06 SET          IMS call list: every IMS call and its state, on every call-state change
"""
import ril4

IMS_MAIN, IMS_ENGINE_SUB, IMS_REGI_SUB = 0x16, 0x09, 0x08
# 16/08 [state][feature mask][net type][ecmp][rat][ext] exactly as Android sent it after its REGISTER
# 200 OK (cap/login_decoded.txt): registered, features 0x0b, RAT 6 (LTE)
REGISTERED_VOICE_SMS = bytes([0x01, 0x0b, 0x00, 0x00, 0x06, 0x00])
UNREGISTERED = bytes([0x00, 0x00, 0x00, 0x00, 0x06, 0x00])
CALL_MAIN, CALL_LIST_SUB = 0x02, 0x06
ENGINE_ON = bytes([1, 0])

CALL_TYPE_VOICE = b"\x00\x01"        # u16 LE 0x0100
SINGLE_CALL_TI = 0                   # GetImsTidAfterSrvcc: one non-conference call -> TI 0
DIRECTION_MO, DIRECTION_MT = 1, 2
TON_NPI_UNKNOWN_ISDN = 0x81
# RIL_OemImsCall state + 1
STATUS_ACTIVE, STATUS_DIALING, STATUS_ALERTING, STATUS_INCOMING = 1, 3, 4, 5
MAX_NUMBER_LEN = 0xFF


def call_list(number, outgoing, status):
    """02/06 payload for one call, or an empty list (status None) once no call is left."""
    if status is None:
        return bytes([0])
    digits = number.encode("ascii", "replace")[:MAX_NUMBER_LEN]
    direction = DIRECTION_MO if outgoing else DIRECTION_MT
    return bytes([1]) + CALL_TYPE_VOICE + bytes(
        [SINGLE_CALL_TI, direction, status, 0, len(digits), TON_NPI_UNKNOWN_ISDN]) + digits


def send(ril, main, sub, payload, log=print):
    """-> GEN_RES status (0 ok), or the OSError when the modem is unreachable (never raises:
    this runs in teardown paths too)."""
    try:
        status = ril4.gen_res_status(ril.txn(main, sub, ril4.SET, payload, timeout=3.0))
    except OSError as err:
        status = err
    if status != 0:
        log("  modem %02x/%02x %s -> status %r" % (main, sub, payload.hex(), status))
    return status


def engine_on(ril, log=print):
    return send(ril, IMS_MAIN, IMS_ENGINE_SUB, ENGINE_ON, log)


def ims_registration(ril, registered, log=print):
    """16/08 IMS_REGI: tell the modem the IMS registration state and its features (Android sends it
    after every REGISTER 200 OK; without it the modem does not know VoLTE is up)."""
    return send(ril, IMS_MAIN, IMS_REGI_SUB, REGISTERED_VOICE_SMS if registered else UNREGISTERED, log)


def report_call(ril, number, outgoing, status, log=print):
    return send(ril, CALL_MAIN, CALL_LIST_SUB, call_list(number, outgoing, status), log)
