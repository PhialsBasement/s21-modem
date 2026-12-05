"""Send AMR/AMR-WB frames from a storage file as RTP, one frame per packet every 20 ms
(RFC 3550 + RFC 4867), from a given UDP socket to the remote media endpoint."""
import random, struct, threading, time
import rtp_amr

FRAME_SECONDS = 0.020
RTP_VERSION_BYTE = 0x80

class RtpSender:
    def __init__(self, sock, remote, payload_type, storage_path, octet_align):
        self.sock, self.remote, self.payload_type = sock, remote, payload_type
        self.codec, self.frames = rtp_amr.read_storage(storage_path)
        self.octet_align = octet_align
        self.samples_per_frame = rtp_amr.CODECS[self.codec]["frame_samples"]
        self.sent = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def _packet(self, index, frame):
        marker = 0x80 if index == 0 else 0                # first packet of the talkspurt
        header = struct.pack(">BBHII", RTP_VERSION_BYTE, marker | self.payload_type,
                             (self.seq0 + index) & 0xffff,
                             (self.ts0 + index * self.samples_per_frame) & 0xffffffff, self.ssrc)
        return header + rtp_amr.packetize(*frame, self.octet_align, self.codec)

    def _run(self):
        self.seq0, self.ts0, self.ssrc = random.getrandbits(16), random.getrandbits(32), random.getrandbits(32)
        start = time.monotonic()
        for index, frame in enumerate(self.frames):
            if self._stop.is_set():
                return
            self.sock.sendto(self._packet(index, frame), self.remote)
            self.sent += 1
            delay = start + (index + 1) * FRAME_SECONDS - time.monotonic()   # no drift
            if delay > 0:
                time.sleep(delay)

    def stop(self):
        """-> packets sent."""
        self._stop.set()
        self._thread.join()
        return self.sent
