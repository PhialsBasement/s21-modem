"""SIP over TCP (RFC 3261 s18.3 Content-Length framing) toward a P-CSCF, plus an optional
listener on our server port for requests the network sends us (TCP or UDP).
Responses we send go back on the connection the last request arrived on."""
import re, select, socket, struct, time

RECV_CHUNK = 65535
ABORT_ON_CLOSE = struct.pack("ii", 1, 0)    # struct linger {l_onoff=1, l_linger=0 s}: close sends RST
# TCP keepalive on the P-CSCF connection: first probe after 5 min idle, then 3 probes 30 s apart
KEEPALIVE_IDLE_S, KEEPALIVE_INTERVAL_S, KEEPALIVE_PROBES = 300, 30, 3
_CONTENT_LENGTH = re.compile(rb"^(?:content-length|l)\s*:\s*(\d+)\s*$", re.I | re.M)

def split_messages(buf):
    """-> (complete messages, leftover bytes). Leading CRLF keep-alives are dropped."""
    msgs = []
    while True:
        buf = buf.lstrip(b"\r\n")
        head_end = buf.find(b"\r\n\r\n")
        if head_end < 0:
            return msgs, buf
        m = _CONTENT_LENGTH.search(buf[:head_end])
        total = head_end + 4 + (int(m.group(1)) if m else 0)
        if len(buf) < total:
            return msgs, buf
        msgs.append(buf[:total]); buf = buf[total:]

def _family(ip):
    return socket.AF_INET6 if ":" in ip else socket.AF_INET

class TcpSipTransport:
    def __init__(self, local_ip, pcscf, pcscf_port, local_port=0, listen_port=None, timeout=8.0):
        self.timeout = timeout
        self.local_ip, self.pcscf, self.pcscf_port = local_ip, pcscf, pcscf_port
        self.buffers = {}
        self.main = self._connect_main(local_port)
        self.listener = self.udp = None
        if listen_port:
            self.listener = socket.socket(_family(local_ip), socket.SOCK_STREAM)
            self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.listener.bind((local_ip, listen_port)); self.listener.listen(4)
            self.udp = socket.socket(_family(local_ip), socket.SOCK_DGRAM)
            self.udp.bind((local_ip, listen_port))
        self.pending = []
        self.reply_to = None          # where the last inbound request came from

    def _connect_main(self, local_port):
        """Our connection to the P-CSCF, from our protected client port (fixed by the IPsec SAs)."""
        sock = socket.socket(_family(self.local_ip), socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.local_ip, local_port))
        # a silently dead path (P-CSCF restart, bearer loss) shows up as a reset -> reconnect
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, KEEPALIVE_IDLE_S)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, KEEPALIVE_INTERVAL_S)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, KEEPALIVE_PROBES)
        sock.settimeout(self.timeout)
        sock.connect((self.pcscf, self.pcscf_port))
        self.buffers[sock] = b""
        return sock

    def _reconnect_main(self):
        """The P-CSCF closed or reset our connection: open a new one over the same SAs. The
        registration stays valid; an OSError here means the path is really gone."""
        local_port = self.main.getsockname()[1]
        self._abort(self.main)
        self.buffers.pop(self.main, None)
        self.main = self._connect_main(local_port)

    def send_b(self, data):
        if data.startswith(b"SIP/2.0") and self.reply_to:
            self.reply_to(data)
            return
        if self.main not in self.buffers:
            self._reconnect_main()
        self.main.sendall(data)

    def recv_b(self, timeout):
        end = time.time() + timeout
        while not self.pending:
            left = end - time.time()
            if left <= 0:
                return None
            readable, _, _ = select.select(self._sockets(), [], [], left)
            for sock in readable:
                self._read(sock)
        msg, source = self.pending.pop(0)
        if not msg.startswith(b"SIP/2.0"):
            self.reply_to = source
        return msg

    def send(self, text):
        self.send_b(text.encode("latin-1") if isinstance(text, str) else text)

    def recv(self, timeout):
        msg = self.recv_b(timeout)
        return msg.decode("latin-1") if msg is not None else None

    def sendrecv(self, text):
        """Send a request, return the first final (>=200) response as text."""
        self.send_b(text.encode() if isinstance(text, str) else text)
        end = time.time() + self.timeout
        while time.time() < end:
            msg = self.recv_b(end - time.time())
            if msg and re.match(rb"SIP/2\.0 [2-6]\d\d", msg):
                return msg.decode("utf-8", "replace")
        raise TimeoutError("no final SIP response")

    def _sockets(self):
        return list(self.buffers) + [s for s in (self.listener, self.udp) if s]

    def _read(self, sock):
        if sock is self.listener:
            conn, _ = sock.accept()
            self.buffers[conn] = b""
            return
        if sock is self.udp:
            data, addr = sock.recvfrom(RECV_CHUNK)
            self.pending.append((data, lambda reply, a=addr: self.udp.sendto(reply, a)))
            return
        try:
            data = sock.recv(RECV_CHUNK)
        except ConnectionError:            # reset by the peer: same as a close
            data = b""
        if not data:
            self._drop(sock)
            return
        msgs, self.buffers[sock] = split_messages(self.buffers[sock] + data)
        self.pending += [(m, sock.sendall) for m in msgs]

    def _drop(self, sock):
        """A connection the peer closed or reset. The network opens inbound ones per transaction
        and may drop them any time; losing our own one is repaired by reconnecting."""
        del self.buffers[sock]
        if sock is self.main:
            self._reconnect_main()
        else:
            sock.close()

    @staticmethod
    def _abort(sock):
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, ABORT_ON_CLOSE)
        except OSError:
            pass
        sock.close()

    def close(self):
        """Abort (RST) the TCP connections: the session's SAs and address go right after this,
        so a graceful FIN could never complete and would leave the fixed SA port tied up."""
        for sock in set(self.buffers) | {self.main}:
            self._abort(sock)
        for sock in (self.listener, self.udp):
            if sock:
                sock.close()
