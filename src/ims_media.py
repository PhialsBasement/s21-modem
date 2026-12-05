"""Modem voice engine control for one VoLTE call (IPC main 0x16). The CP does RTP + codec;
the AP tells it the PDN, the RTP endpoints, the codec and when to start/stop.
Layouts are from Android's live sequence for a call to 101 on Telstra (2026-12-04, ipc_cap.py);
bytes whose meaning is still unknown are replayed as named constants."""
import ipaddress
import ril4

IMS_MAIN = 0x16
SUB_CHANNEL, SUB_CODEC, SUB_RTP_MEDIA, SUB_DTMF, SUB_MEDIA_PARAMS, SUB_PDN, SUB_CALL_ACTIVE = (
    0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x12)
CHANNEL_ID = 0x00
CHANNEL_CREATE, CHANNEL_RELEASE, CHANNEL_SET_ADDRESSES = 0x01, 0x02, 0x03
RTP_START, RTP_STOP, DIRECTION_SENDRECV = 0x01, 0x02, 0x03
FAMILY_IPV6 = 0x02
CHANNEL_FRAME_LEN = 47                               # 0x16/01 payload is fixed-size
CHANNEL_TRAILER = bytes.fromhex("013a00")            # unknown; constant in every 0x16/01 seen
PDN_PROFILE = 7                                      # u32 after the address; Android sent 7 for IMS
PDN_NAME, PDN_NAME_LEN = b"lte_ims", 16
AMR_WB_CODEC = 0x07                                  # codec id beside the AMR-WB payload type
AMR_WB_CLOCK = 16000
# 0x16/02 for AMR-WB: PT @6/@28 and clock @7 filled in; the rest as Android sent it.
CODEC_TEMPLATE = bytes.fromhex(
    "00ff2100000774803e0010000014140100000000000001000000070074"
    "0000000000000000000000000000000000000000000000000000000000")
CODEC_PT_OFFSETS, CODEC_CLOCK_OFFSET = (6, 28), 7
# 0x16/05: meaning unknown (bandwidth / RTCP timers?); replayed verbatim.
MEDIA_PARAMS = bytes.fromhex(
    "008e20ff011400000014000000ffffff0000000000000000"
    "0000000000000000000000000000000000000000000000ff"
    "00000091050000db010000000000000000000000000000")

def _ipv6(ip):
    addr = ipaddress.ip_address(ip)
    if addr.version != 6:
        raise ValueError("modem media frames are only decoded for IPv6, got %s" % ip)
    return bytes([FAMILY_IPV6]) + addr.packed

def pdn(local_ip):
    name = PDN_NAME.ljust(PDN_NAME_LEN, b"\0")
    return _ipv6(local_ip) + PDN_PROFILE.to_bytes(4, "little") + name + b"\x01"

def channel_create():
    return bytes([CHANNEL_ID, CHANNEL_CREATE]).ljust(CHANNEL_FRAME_LEN - len(CHANNEL_TRAILER), b"\0") + CHANNEL_TRAILER

def channel_addresses(local_ip, local_rtp, remote_ip, remote_rtp):
    """RTCP is RTP+1 on both ends (RFC 3550), as in Android's frame."""
    ports = b"".join(p.to_bytes(2, "little") for p in (local_rtp + 1, remote_rtp + 1, local_rtp, remote_rtp))
    return bytes([CHANNEL_ID, CHANNEL_SET_ADDRESSES]) + ports + _ipv6(remote_ip) + _ipv6(local_ip) + CHANNEL_TRAILER

def channel_release():
    return bytes.fromhex("0002" + "ff" * 9 + "00" * 16 + "ff" + "00" * 16 + "ff") + CHANNEL_TRAILER[1:]

def codec_amr_wb(payload_type):
    frame = bytearray(CODEC_TEMPLATE)
    for off in CODEC_PT_OFFSETS:
        frame[off] = payload_type
    frame[CODEC_CLOCK_OFFSET:CODEC_CLOCK_OFFSET + 2] = AMR_WB_CLOCK.to_bytes(2, "little")
    return bytes(frame)

def dtmf(payload_type, clock):
    return bytes([CHANNEL_ID, payload_type, 0x00]) + clock.to_bytes(2, "little") + bytes([payload_type])

def rtp_media(action):
    return bytes([action, CHANNEL_ID, DIRECTION_SENDRECV, 0x01])

def start_sequence(local_ip, local_rtp, remote_ip, remote_rtp, voice_pt, dtmf_pt=None):
    """(sub, payload) in the order Android sends them once the call is answered."""
    seq = [(SUB_CALL_ACTIVE, b"\x01"), (SUB_PDN, pdn(local_ip)), (SUB_CHANNEL, channel_create()),
           (SUB_CHANNEL, channel_addresses(local_ip, local_rtp, remote_ip, remote_rtp)),
           (SUB_CODEC, codec_amr_wb(voice_pt))]
    if dtmf_pt is not None:
        seq.append((SUB_DTMF, dtmf(dtmf_pt, AMR_WB_CLOCK)))
    return seq + [(SUB_MEDIA_PARAMS, MEDIA_PARAMS), (SUB_RTP_MEDIA, rtp_media(RTP_START))]

def stop_sequence():
    return [(SUB_RTP_MEDIA, rtp_media(RTP_STOP)), (SUB_CHANNEL, channel_release()), (SUB_CALL_ACTIVE, b"\x00")]

class ModemMedia:
    """Sends the sequences, one GEN_RES per command. -> list of (sub, status) for the runner."""
    def __init__(self, ril, log=print):
        self.ril, self.log = ril, log

    def run(self, sequence):
        results = []
        for sub, payload in sequence:
            status = ril4.gen_res_status(self.ril.txn(IMS_MAIN, sub, ril4.SET, payload, timeout=3.0))
            results.append((sub, status))
            self.log("  [media] 0x16/%02x -> %s" % (sub, "ok" if status == 0 else "status %r" % status))
        return results
