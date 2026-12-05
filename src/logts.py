"""Timestamp every line a daemon writes to stdout/stderr (its log file), e.g.
'2026-12-05 10:41:07.123 IMS registration valid ...'. install() once, early in main.
Thread-safe: lines from the IMS agent thread and the main loop are stamped and never split."""
import sys, threading, time

_lock = threading.Lock()


def stamp(now=None):
    now = time.time() if now is None else now
    return "%s.%03d " % (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)), int(now * 1000) % 1000)


class StampedStream:
    """Wraps a text stream: a timestamp goes in front of the first character of each line."""

    def __init__(self, stream, clock=None):
        self._stream, self._clock = stream, clock
        self._line_start = True

    def write(self, text):
        if not text:
            return 0
        with _lock:
            out = []
            for piece in text.splitlines(keepends=True):
                if self._line_start:
                    out.append(stamp(self._clock() if self._clock else None))
                out.append(piece)
                self._line_start = piece.endswith("\n")
            self._stream.write("".join(out))
            self._stream.flush()
        return len(text)

    def flush(self):
        self._stream.flush()

    def __getattr__(self, name):                  # fileno, isatty, encoding, ... of the real stream
        return getattr(self._stream, name)


def install():
    if not isinstance(sys.stdout, StampedStream):
        sys.stdout = StampedStream(sys.stdout)
    if not isinstance(sys.stderr, StampedStream):
        sys.stderr = StampedStream(sys.stderr)
