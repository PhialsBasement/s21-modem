"""Record every RTP packet arriving on a UDP socket to a file (background thread), for
offline decoding with rtp_amr.py. File: b"RTPREC1\\n", one JSON line, then [u16 BE len][packet]..."""
import json, socket, struct, threading

POLL_SECONDS = 0.2
MAX_DATAGRAM = 2048

class RtpRecorder:
    def __init__(self, sock, path, payload_type, octet_align, codec="AMR-WB"):
        self.sock, self.path = sock, path
        self.meta = {"pt": payload_type, "octet_align": octet_align, "codec": codec}
        self.packets = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def _run(self):
        self.sock.settimeout(POLL_SECONDS)
        with open(self.path, "wb") as f:
            f.write(b"RTPREC1\n" + json.dumps(self.meta).encode() + b"\n")
            while not self._stop.is_set():
                try:
                    packet = self.sock.recv(MAX_DATAGRAM)
                except socket.timeout:
                    continue
                f.write(struct.pack(">H", len(packet)) + packet)
                self.packets += 1

    def stop(self):
        """-> packets recorded."""
        self._stop.set()
        self._thread.join()
        return self.packets
