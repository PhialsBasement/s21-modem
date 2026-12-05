"""Media handling around a connected call, plugged into sip_call.CallDriver (connected/ended)
or sip_uas.CallAnswerer (answered): the modem voice engine, RTP recording, a test tone."""
import ims_media, sip_call
from ap_voice import ApVoice, encoder_mode
from rtp_record import RtpRecorder
from rtp_send import RtpSender

def octet_align(media):
    return "octet-align=1" in media["voice_fmtp"].replace(" ", "")

def codec_name(media):
    """'AMR-WB', 'AMR' or None from an rtpmap like 'AMR-WB/16000/1'."""
    name = media["voice_codec"].split("/")[0].upper()
    return name if name in ("AMR", "AMR-WB") else None

def count_datagrams(sock):
    """Datagrams queued on the AP-side RTP socket (0 = the modem engine took the media)."""
    sock.setblocking(False)
    count = 0
    while True:
        try:
            sock.recv(2048)
        except BlockingIOError:
            return count
        count += 1

class MediaHooks:
    """Start/stop the modem voice engine around the connected call (MODEM_MEDIA=1)."""
    def __init__(self, session, rtp):
        self.session, self.rtp = session, rtp
        self.media = ims_media.ModemMedia(session.ril)
        self.started = None
        self.rtp_before_start = None

    def connected(self, remote_sdp):
        remote = sip_call.parse_sdp_media(remote_sdp)
        print("  [media] remote media: %s" % remote)
        if not remote or codec_name(remote) != "AMR-WB":
            print("  [media] not starting: only AMR-WB is decoded for the engine")
            return
        self.rtp_before_start = count_datagrams(self.rtp)   # arrived before the engine owned the port
        self.started = self.media.run(ims_media.start_sequence(
            self.session.local, self.rtp.getsockname()[1], remote["ip"], remote["port"],
            remote["voice_pt"], remote["dtmf_pt"]))

    def ended(self):
        if self.started is None:
            return
        self.media.run(ims_media.stop_sequence())
        # the CP's media events (16/05, 16/0b, 16/0a) are only read during our commands
        for f in self.session.ril.unsol:
            if f.main == ims_media.IMS_MAIN:
                print("  [media] modem push 16/%02x t%d %s" % (f.sub, f.type, f.payload.hex()))
        self.session.ril.unsol.clear()

    def report(self):
        pushed = [f for f in self.session.ril.unsol if f.main == ims_media.IMS_MAIN]
        print("  %-16s: %s" % ("modem 0x16 push", ["%02x:%s" % (f.sub, f.payload[:24].hex()) for f in pushed]))
        print("  %-16s: before engine start %s, after %d" % (
            "RTP at AP socket", self.rtp_before_start, count_datagrams(self.rtp)))

class ApVoiceHooks:
    """Call voice on the AP (ap_voice): decode/play the downlink, encode/send the microphone."""
    def __init__(self, rtp, log=print):
        self.rtp, self.log, self.voice = rtp, log, None

    def connected(self, remote_sdp):
        if self.voice:                     # a later 200 after the 183 that started it: one engine per call
            return
        remote = sip_call.parse_sdp_media(remote_sdp)
        self.log("  [voice] remote media: %s" % remote)
        if not remote or codec_name(remote) != "AMR-WB":
            self.log("  [voice] not started: only AMR-WB is handled")
            return
        self.voice = ApVoice(self.rtp, (remote["ip"], remote["port"]), remote["voice_pt"],
                             octet_align(remote), encoder_mode(remote["voice_fmtp"]))
        if remote["dtmf_pt"] is not None:
            self.voice.enable_dtmf(remote["dtmf_pt"], remote["dtmf_clock"])
        self.voice.start()

    def send_dtmf(self, digits):
        """-> False when there is no voice or the call negotiated no telephone-event."""
        return bool(self.voice) and self.voice.send_dtmf(digits)

    def ended(self):
        if self.voice:
            self.log("  [voice] RTP received %d, sent %d" % self.voice.stop())
            self.voice = None

    def report(self):
        pass

class RecordHooks:
    """Record the RTP arriving on a socket for the negotiated voice codec.
    connected(remote_sdp) for the calling side, answered(answer_sdp) for the answering side."""
    def __init__(self, rtp, path, label="record"):
        self.rtp, self.path, self.label, self.recorder = rtp, path, label, None

    def connected(self, remote_sdp):
        self.answered(remote_sdp)

    def answered(self, sdp):
        media = sip_call.parse_sdp_media(sdp)
        print("  [%s] SDP: %s" % (self.label, media))
        if not media or not codec_name(media):
            return
        self.recorder = RtpRecorder(self.rtp, self.path, media["voice_pt"], octet_align(media), codec_name(media))
        self.recorder.start()

    def ended(self):
        if self.recorder:
            print("  [%s] %d RTP packets -> %s" % (self.label, self.recorder.stop(), self.path))
            self.recorder = None

    def report(self):
        pass

class ToneHooks:
    """Send a pre-encoded AMR/AMR-WB storage file as RTP once the call connects (TONE_FILE=path)."""
    def __init__(self, rtp, tone_path):
        self.rtp, self.tone_path, self.sender = rtp, tone_path, None

    def connected(self, remote_sdp):
        remote = sip_call.parse_sdp_media(remote_sdp)
        print("  [tone] remote media: %s" % remote)
        if not remote or not codec_name(remote):
            return
        sender = RtpSender(self.rtp, (remote["ip"], remote["port"]), remote["voice_pt"],
                           self.tone_path, octet_align(remote))
        if sender.codec != codec_name(remote):
            print("  [tone] not sending: file is %s, call negotiated %s" % (sender.codec, codec_name(remote)))
            return
        self.sender = sender
        self.sender.start()

    def ended(self):
        if self.sender:
            print("  [tone] %d RTP packets sent" % self.sender.stop())
            self.sender = None

    def report(self):
        pass
