#!/usr/bin/env python3
"""modemd: the one owner of a modem IPC channel (/dev/umts_ipcN), shared by many clients.

Clients (ril4.Ril4 via open_slot) connect to a SOCK_SEQPACKET socket and exchange the same
IPC 4.1 frames they would write to the device. Each request gets a daemon-wide sequence number
on its way to the modem; the reply's aseq is mapped back and sent only to the requester.
Frames that answer no pending request (unsolicited) go to every client.

Run as root after cpboot.py: modemd.py [--dev /dev/umts_ipc0]
"""
import argparse, functools, os, select, signal, socket, sys, time
import ril4, logts

print = functools.partial(print, flush=True)
MSEQ_OFF, ASEQ_OFF = 2, 3           # frame bytes: len(2) mseq aseq main sub type payload
MSEQ_MIN, MSEQ_MAX = 1, 254         # 0 and 0xff are never used as sequence numbers
PENDING_TIMEOUT_S = 60              # a request the modem never answers frees its number after this
MAX_PACKET = 65536
MODEM_READ = 8192
LISTEN_BACKLOG = 8


class Multiplexer:
    """Sequence-number mapping between clients and the modem; no I/O, so it is testable."""

    def __init__(self):
        self.pending = {}           # daemon mseq -> (client, client mseq, time sent)
        self.next_mseq = MSEQ_MIN

    def to_modem(self, client, frame, now):
        """Rewrite a client frame's mseq to a free daemon one. -> frame for the modem."""
        self.expire(now)
        mseq = self._free_mseq()
        self.pending[mseq] = (client, frame[MSEQ_OFF], now)
        return frame[:MSEQ_OFF] + bytes([mseq]) + frame[MSEQ_OFF + 1:]

    def from_modem(self, frame):
        """-> (client or None for broadcast, frame with the client's own aseq restored)."""
        entry = self.pending.pop(frame[ASEQ_OFF], None)
        if not entry:
            return None, frame
        client, client_mseq, _ = entry
        return client, frame[:ASEQ_OFF] + bytes([client_mseq]) + frame[ASEQ_OFF + 1:]

    def forget(self, client):
        self.pending = {m: e for m, e in self.pending.items() if e[0] is not client}

    def expire(self, now):
        self.pending = {m: e for m, e in self.pending.items() if now - e[2] < PENDING_TIMEOUT_S}

    def _free_mseq(self):
        span = MSEQ_MAX - MSEQ_MIN + 1
        for _ in range(span):
            mseq = self.next_mseq
            self.next_mseq = MSEQ_MIN + (mseq - MSEQ_MIN + 1) % span
            if mseq not in self.pending:
                return mseq
        oldest = min(self.pending, key=lambda m: self.pending[m][2])   # all in use: reuse the oldest
        del self.pending[oldest]
        return oldest


class Daemon:
    def __init__(self, dev):
        self.modem = os.open(dev, os.O_RDWR | os.O_NONBLOCK)
        self.path = ril4.modemd_socket(dev)
        if os.path.exists(self.path):
            os.unlink(self.path)                 # left by a daemon that did not exit cleanly
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.listener.bind(self.path)
        os.chmod(self.path, 0o600)
        self.listener.listen(LISTEN_BACKLOG)
        self.clients = []
        self.mux = Multiplexer()
        print("modemd: %s on %s" % (dev, self.path))

    def run(self):
        while True:
            readable, _, _ = select.select([self.modem, self.listener] + self.clients, [], [])
            for source in readable:
                self._handle(source)

    def _handle(self, source):
        if source is self.listener:
            client, _ = self.listener.accept()
            client.setblocking(False)
            self.clients.append(client)
        elif source is self.modem:
            self._from_modem()
        else:
            self._from_client(source)

    def _from_modem(self):
        try:
            data = os.read(self.modem, MODEM_READ)
        except BlockingIOError:
            return
        for frame in ril4.split_frames(data):
            client, raw = self.mux.from_modem(frame.raw)
            for target in ([client] if client else list(self.clients)):
                self._send(target, raw)

    def _from_client(self, client):
        try:
            data = client.recv(MAX_PACKET)
        except BlockingIOError:
            return
        except OSError:
            data = b""                           # connection reset: treat as gone
        if not data:
            self._drop(client)
            return
        for frame in ril4.split_frames(data):
            os.write(self.modem, self.mux.to_modem(client, frame.raw, time.time()))

    def _send(self, client, raw):
        try:
            client.send(raw)
        except BlockingIOError:
            print("modemd: client not reading, frame dropped")
        except OSError:
            self._drop(client)

    def _drop(self, client):
        if client in self.clients:
            self.clients.remove(client)
        self.mux.forget(client)
        client.close()

    def close(self):
        for client in list(self.clients):
            self._drop(client)
        self.listener.close()
        if os.path.exists(self.path):
            os.unlink(self.path)
        os.close(self.modem)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dev", default="/dev/umts_ipc0")
    args = ap.parse_args()
    logts.install()
    daemon = Daemon(args.dev)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        daemon.run()
    except KeyboardInterrupt:
        pass
    finally:
        daemon.close()


if __name__ == "__main__":
    main()
