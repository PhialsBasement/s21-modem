"""Call voice on the application processor: the network's AMR-WB RTP is decoded and played through
PulseAudio, the microphone is encoded to AMR-WB and sent as RTP (RFC 3550 + RFC 4867).

Earpiece / loudspeaker routing is p3s-callaudio's job (device package), driven by the dialer.
Used because the modem's own voice engine never takes the call's RTP on this stack (re/ril/NOTES.md).
Codecs: libopencore-amrwb (decoder) and libvo-amrwbenc (encoder), both in 3GPP storage format
(one header byte [FT<<3 | Q<<2] + speech bits)."""
import collections, ctypes, os, random, re, socket, struct, subprocess, threading
import rtp_amr

CODEC = "AMR-WB"
RATE, FRAME_SAMPLES = 16000, 320                      # 20 ms frames
FRAME_BYTES = FRAME_SAMPLES * 2                       # s16le mono
MAX_STORAGE_FRAME = 61                                # header + 477 bits (mode 8)
DEFAULT_MODE = 2                                      # 12.65 kbit/s, in every operator's mode-set
MAX_MODE = 8
MAX_CONCEALED_GAP = 10                                # lost frames filled in; larger jumps are a reset
RECV_TIMEOUT_S = 0.2
RTP_VERSION_BYTE, MARKER = 0x80, 0x80
# DTMF as RFC 4733 telephone-events on the voice stream: per digit a 100 ms tone (5 frames), the end
# packet sent 3 times, then a 40 ms gap; voice is not sent while a digit plays
DTMF_EVENTS = {d: i for i, d in enumerate("0123456789*#ABCD")}
DTMF_TONE_FRAMES, DTMF_END_REPEATS, DTMF_GAP_FRAMES = 5, 3, 2
DTMF_VOLUME_DBM0 = 10                                 # -10 dBm0
EVENT_END = 0x80
PULSE_LATENCY_MS = "60"
# the desktop session's PulseAudio (the bridge runs as root)
PULSE_USER_UID, PULSE_USER_HOME = 10000, "/home/user"


def pulse_env():
    env = dict(os.environ)
    env["PULSE_SERVER"] = "unix:/run/user/%d/pulse/native" % PULSE_USER_UID
    env["PULSE_COOKIE"] = os.path.join(PULSE_USER_HOME, ".config/pulse/cookie")
    return env


def pulse_stream(direction):
    """pacat playback or parec capture of raw 16 kHz mono s16le."""
    tool = "pacat" if direction == "play" else "parec"
    args = [tool, "--raw", "--format=s16le", "--rate=%d" % RATE, "--channels=1",
            "--latency-msec=" + PULSE_LATENCY_MS]
    pipe = {"stdin": subprocess.PIPE} if direction == "play" else {"stdout": subprocess.PIPE}
    return subprocess.Popen(args, env=pulse_env(), stderr=subprocess.DEVNULL, **pipe)


def encoder_mode(fmtp):
    """Highest mode the far end allows (mode-set), capped at the default when none is given."""
    found = re.search(r"mode-set=([\d,\s]+)", fmtp)
    if not found:
        return DEFAULT_MODE
    modes = [int(m) for m in found.group(1).replace(" ", "").split(",") if m.isdigit() and int(m) <= MAX_MODE]
    return max(modes) if modes else DEFAULT_MODE


class AmrWb:
    """Decoder + encoder state from the system codec libraries."""
    def __init__(self):
        self.dec_lib = ctypes.CDLL("libopencore-amrwb.so.0")
        self.enc_lib = ctypes.CDLL("libvo-amrwbenc.so.0")
        self.dec_lib.D_IF_init.restype = ctypes.c_void_p
        self.dec_lib.D_IF_decode.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_int]
        self.dec_lib.D_IF_exit.argtypes = [ctypes.c_void_p]
        self.enc_lib.E_IF_init.restype = ctypes.c_void_p
        self.enc_lib.E_IF_encode.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
        self.enc_lib.E_IF_exit.argtypes = [ctypes.c_void_p]
        self.dec = self.dec_lib.D_IF_init()
        self.enc = self.enc_lib.E_IF_init()

    def decode(self, storage_frame):
        """One storage frame -> 640 bytes of PCM (lost / no-data frames are concealed)."""
        pcm = ctypes.create_string_buffer(FRAME_BYTES)
        self.dec_lib.D_IF_decode(self.dec, bytes(storage_frame), pcm, 0)
        return pcm.raw

    def encode(self, pcm, mode):
        """640 bytes of PCM -> one storage frame."""
        out = ctypes.create_string_buffer(MAX_STORAGE_FRAME)
        size = self.enc_lib.E_IF_encode(self.enc, mode, pcm, out, 0)
        return out.raw[:size]

    def close(self):
        self.dec_lib.D_IF_exit(self.dec)
        self.enc_lib.E_IF_exit(self.enc)


class ApVoice:
    """Both directions of one call's voice. start() after the SDP answer, stop() at hang-up."""
    def __init__(self, sock, remote, payload_type, octet_align, mode, codec=None, open_stream=pulse_stream):
        self.sock, self.remote, self.pt = sock, remote, payload_type
        self.octet_align, self.mode = octet_align, mode
        self.codec = codec or AmrWb()
        self.open_stream = open_stream
        self.received = self.sent = 0
        self.dtmf_pt, self.dtmf_clock = None, None
        self.dtmf_queue = collections.deque()         # digits waiting; appended from other threads
        self.dtmf_frames = []                         # telephone-event payloads for the coming frames
        self.seq, self.timestamp, self.ssrc = random.getrandbits(16), random.getrandbits(32), random.getrandbits(32)
        self.first = True
        self._stop = threading.Event()
        self._threads = []
        self.player = self.recorder = None

    def start(self):
        self.player = self.open_stream("play")
        self.recorder = self.open_stream("record")
        self.sock.settimeout(RECV_TIMEOUT_S)
        for target in (self._downlink, self._uplink):
            thread = threading.Thread(target=target, daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self):
        """-> (packets received, packets sent)."""
        self._stop.set()
        if self.recorder:
            self.recorder.kill()                      # unblocks the uplink thread's read
            self.recorder.wait()
        for thread in self._threads:
            thread.join()
        if self.player:
            try:
                self.player.stdin.close()
            except BrokenPipeError:
                pass
            self.player.kill()
            self.player.wait()
        self.codec.close()
        return self.received, self.sent

    def _downlink(self):
        last_seq = None
        while not self._stop.is_set():
            try:
                packet = self.sock.recv(2048)
            except socket.timeout:
                continue
            except OSError:
                return
            pcm = self.play_packet(packet, last_seq)
            if pcm is None:
                continue
            last_seq, data = pcm
            try:
                self.player.stdin.write(data)
                self.player.stdin.flush()
            except (BrokenPipeError, ValueError):
                return

    def play_packet(self, packet, last_seq):
        """RTP packet -> (seq, PCM for its frames plus concealment of lost ones), None if not voice."""
        parsed = rtp_amr.rtp_payload(packet)
        if parsed is None or packet[1] & 0x7f != self.pt:
            return None
        seq, payload = parsed
        self.received += 1
        pcm = []
        if last_seq is not None:
            missing = (seq - last_seq - 1) & 0xffff
            if missing <= MAX_CONCEALED_GAP:
                lost = rtp_amr.storage_frame(rtp_amr.NO_DATA, 0, b"")
                pcm += [self.codec.decode(lost) for _ in range(missing)]   # decoder state advances per frame
        for frame in rtp_amr.frames(payload, self.octet_align, CODEC):
            pcm.append(self.codec.decode(rtp_amr.storage_frame(*frame)))
        return seq, b"".join(pcm)

    def enable_dtmf(self, payload_type, clock):
        self.dtmf_pt, self.dtmf_clock = payload_type, clock

    def send_dtmf(self, digits):
        """Queue digits (0-9 * # A-D); -> False when the call negotiated no telephone-event."""
        if self.dtmf_pt is None:
            return False
        self.dtmf_queue.extend(d for d in digits.upper() if d in DTMF_EVENTS)
        return True

    def _uplink(self):
        while not self._stop.is_set():
            pcm = self._read_frame()                  # paces the sender at 20 ms, digit or not
            if pcm is None:
                return
            try:
                self.sock.sendto(self.next_packet(pcm), self.remote)
            except OSError:
                return
            self.sent += 1

    def next_packet(self, pcm):
        """The RTP packet for this 20 ms frame: a telephone-event while a digit plays, else voice."""
        if not self.dtmf_frames and self.dtmf_queue:
            self.dtmf_frames = self.dtmf_schedule(self.dtmf_queue.popleft())
        if self.dtmf_frames:
            kind, payload, start, marker = self.dtmf_frames.pop(0)
            if kind == "event":
                packet = self.rtp_header(self.dtmf_pt, start, marker) + payload
            else:                                     # gap after the digit: voice again
                packet = self.rtp_packet(self.codec.encode(pcm, self.mode), self.seq, self.timestamp, self.ssrc, self.first)
        else:
            packet = self.rtp_packet(self.codec.encode(pcm, self.mode), self.seq, self.timestamp, self.ssrc, self.first)
        self.seq, self.timestamp, self.first = (self.seq + 1) & 0xffff, (self.timestamp + FRAME_SAMPLES) & 0xffffffff, False
        return packet

    def dtmf_schedule(self, digit):
        """Frames for one digit: [(kind, payload, event timestamp, marker)]; the event keeps the
        timestamp of its first frame and its duration grows by one frame per packet (RFC 4733)."""
        event, start = DTMF_EVENTS[digit], self.timestamp
        step = self.dtmf_clock * FRAME_SAMPLES // RATE          # one frame in telephone-event clock units
        frames = [("event", struct.pack(">BBH", event, DTMF_VOLUME_DBM0, step * (i + 1)), start, i == 0)
                  for i in range(DTMF_TONE_FRAMES)]
        end = struct.pack(">BBH", event, EVENT_END | DTMF_VOLUME_DBM0, step * DTMF_TONE_FRAMES)
        frames += [("event", end, start, False)] * DTMF_END_REPEATS
        frames += [("gap", b"", start, False)] * DTMF_GAP_FRAMES
        return frames

    def rtp_header(self, payload_type, timestamp, marker):
        return struct.pack(">BBHII", RTP_VERSION_BYTE, (MARKER if marker else 0) | payload_type,
                           self.seq, timestamp & 0xffffffff, self.ssrc)

    def _read_frame(self):
        data = b""
        while len(data) < FRAME_BYTES:
            chunk = self.recorder.stdout.read(FRAME_BYTES - len(data))
            if not chunk:
                return None
            data += chunk
        return data

    def rtp_packet(self, storage_frame, seq, timestamp, ssrc, first):
        header = storage_frame[0]
        frame_type, quality = (header >> 3) & 0x0f, (header >> 2) & 1
        marker = MARKER if first else 0
        return struct.pack(">BBHII", RTP_VERSION_BYTE, marker | self.pt, seq, timestamp, ssrc) + \
            rtp_amr.packetize(frame_type, quality, storage_frame[1:], self.octet_align, CODEC)
