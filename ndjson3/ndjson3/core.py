"""ndjson3: incremental NDJSON row decoder.

Bytes are buffered until a complete line (terminated by b"\\n") is
available, so any chunking of the input -- byte-by-byte, split inside an
escape sequence, or split inside a multi-byte UTF-8 character -- yields
exactly the same rows as decoding the whole input at once.  UTF-8
continuation bytes never contain 0x0A, and JSON escapes are ASCII
digraphs, so newline scanning on the raw byte stream is safe.

Malformed input never raises: the offending line is rejected with an
error code (see ERROR CODES below) and decoding resumes at the next
line.  Each code is reported at most once.

ERROR CODES
    badver   first line is not a known version marker
    toolong  a data line exceeds 256 characters
    badjson  a data line is not valid JSON for the active version
"""

import json
import math

_VERSIONS = ("__nd1__", "__nd2__", "__nd3__")
_MAX_LINE_CHARS = 256
# A valid line holds at most 256 characters; each character needs at most
# 4 UTF-8 bytes, so a partial line longer than 1024 bytes is guaranteed
# to be over-long and can be dropped without buffering it further.
_MAX_LINE_BYTES = _MAX_LINE_CHARS * 4


class Ndjson3:
    def __init__(self):
        self._buf = bytearray()
        self._started = False   # version line consumed?
        self._version = None    # active version marker, None if badver
        self._overflow = False  # current line already known to be toolong
        self._errors = []
        self._nbytes = 0

    # -- public API -----------------------------------------------------

    def feed(self, chunk):
        """Consume a chunk of bytes, return rows completed by it."""
        out = []
        if not chunk:
            return out
        data = bytes(chunk)
        self._nbytes += len(data)
        if self._overflow:
            # Discard the rest of a line already known to be over-long.
            nl = data.find(b"\n")
            if nl < 0:
                return out
            data = data[nl + 1:]
            self._overflow = False
            if not data:
                return out
        self._buf += data
        self._drain(out)
        return out

    def close(self):
        """Flush any trailing partial line; returns rows it completes."""
        out = []
        if not self._started:
            # The whole input was a single (version) line, possibly empty.
            self._started = True
            ver = bytes(self._buf).decode("utf-8", "replace").strip()
            self._buf.clear()
            if ver in _VERSIONS:
                self._version = ver
            else:
                self._note("badver")
        elif self._buf and not self._overflow:
            line = bytes(self._buf)
            self._buf.clear()
            self._line(line, out)
        else:
            self._buf.clear()
        self._overflow = False
        return out

    def cost(self):
        """Total number of input bytes consumed."""
        return self._nbytes

    def errors(self):
        """Error codes seen so far, each reported once, in first-seen order."""
        return list(self._errors)

    # -- internals ------------------------------------------------------

    def _note(self, code):
        if code not in self._errors:
            self._errors.append(code)

    def _drain(self, out):
        buf = self._buf
        start = 0
        while True:
            nl = buf.find(b"\n", start)
            if nl < 0:
                break
            line = bytes(buf[start:nl])
            start = nl + 1
            self._line(line, out)
        if start:
            del buf[:start]
        # Bound memory: a partial line that is already provably over-long
        # (more than 4 bytes per allowed character) is dropped; the rest
        # of that line is discarded as it arrives.
        if self._started and len(buf) > _MAX_LINE_BYTES:
            buf.clear()
            self._overflow = True
            self._note("toolong")

    def _line(self, raw, out):
        text = raw.decode("utf-8", "replace")
        if not self._started:
            self._started = True
            ver = text.strip()
            if ver in _VERSIONS:
                self._version = ver
            else:
                self._note("badver")
            return
        if self._version is None:
            # Unknown version: rows cannot be interpreted.
            return
        if not text.strip():
            return
        if len(text) > _MAX_LINE_CHARS:
            self._note("toolong")
            return
        try:
            obj = json.loads(text)
        except Exception:
            self._note("badjson")
            return
        try:
            if self._version == "__nd1__":
                out.append(float(obj["v"]))
            elif self._version == "__nd2__":
                out.append(_accurate_sum(obj["t"], obj["v"]))
            else:
                out.extend(float(x) for x in obj)
        except Exception:
            self._note("badjson")


def _accurate_sum(a, b):
    """Sum two JSON numbers with negligible rounding error.

    Integers are summed exactly before a single rounding to float;
    anything else goes through math.fsum, which is correctly rounded.
    """
    if isinstance(a, int) and isinstance(b, int):
        return float(a + b)
    return math.fsum((float(a), float(b)))
