"""Shared SIP test fixtures: a Telstra-style MT INVITE (Android's real audio offer) and
in-dialog requests for it."""

class Cfg:
    impu = "sip:001010123456789@ims.mnc001.mcc505.3gppnetwork.org"
    local_ip = "2001:db8::1"; local_port = 7901

# Audio part of Android's real INVITE offer (call to 101 on Telstra, 2026-12-04).
ANDROID_OFFER = "\r\n".join([
    "v=0", "o=SAMSUNG-IMS-UE 10451688876 0 IN IP6 2001:db8::9", "s=SS VOIP", "c=IN IP6 2001:db8::9", "t=0 0",
    "m=audio 1234 RTP/AVP 112 116 107 118 96 111 110",
    "a=rtpmap:112 EVS/16000", "a=fmtp:112 br=9.6-24.4;bw=nb-swb;ch-aw-recv=2",
    "a=rtpmap:116 AMR-WB/16000/1", "a=fmtp:116 mode-change-capability=2;max-red=220",
    "a=rtpmap:107 AMR-WB/16000/1", "a=rtpmap:118 AMR/8000/1", "a=rtpmap:96 AMR/8000/1",
    "a=rtpmap:111 telephone-event/16000", "a=fmtp:111 0-15",
    "a=rtpmap:110 telephone-event/8000", "a=fmtp:110 0-15", "a=sendrecv", ""])

def invite(body=ANDROID_OFFER):
    return ("INVITE sip:001010123456789@[2001:db8::1]:7901 SIP/2.0\r\n"
            "Via: SIP/2.0/TCP [2001:db8::2]:10100;branch=z9hG4bKpcscf\r\n"
            "Via: SIP/2.0/TCP [2001:db8::3]:5060;branch=z9hG4bKscscf\r\n"
            "Record-Route: <sip:[2001:db8::2]:10100;transport=tcp;lr>\r\n"
            "From: <sip:+61400000000@connect.telstra.com>;tag=caller\r\n"
            "To: <sip:+61400000000@connect.telstra.com>\r\n"
            "Call-ID: mt-1\r\nCSeq: 1 INVITE\r\nContent-Type: application/sdp\r\n"
            "Content-Length: %d\r\n\r\n%s" % (len(body), body))

def request(method, cseq, to_tag=None):
    """CANCEL copies the INVITE's untagged To; in-dialog ACK/BYE carry the tag we issued."""
    to = "<sip:+61400000000@connect.telstra.com>" + (";tag=" + to_tag if to_tag else "")
    return ("%s sip:x SIP/2.0\r\nVia: SIP/2.0/TCP [2001:db8::2]:10100;branch=z9hG4bK%s\r\n"
            "From: <sip:+61400000000@connect.telstra.com>;tag=caller\r\nTo: %s\r\n"
            "Call-ID: mt-1\r\nCSeq: %d %s\r\nContent-Length: 0\r\n\r\n" % (method, method.lower(), to, cseq, method))
