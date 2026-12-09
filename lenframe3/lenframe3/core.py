"""lenframe3

Streaming length-prefixed frame decoder.

Wire format (all multi-byte integers are big-endian):

* version 1: ``0x01`` + 1-byte length + ``length`` body bytes
* version 2: ``0x02`` + 2-byte length + ``length`` body bytes
* version 3: ``0x03`` + 4-byte length + ``length`` body bytes
             + 1 checksum byte (``sum(body) & 0xFF``)

A successfully decoded frame yields ``float(sum(body))``.  Frames may be
split across any number of ``feed`` calls at arbitrary byte boundaries;
the decoded record stream is identical to parsing the whole buffer at
once.  Malformed frames are reported through :meth:`errors` instead of
raising, so a bad record can never terminate the host process.
"""


class LenFrame3:
    # Parser states ----------------------------------------------------
    _MAGIC = 0          # waiting for the version byte
    _LEN1 = 1           # v1: reading the single length byte
    _LEN2 = 2           # v2: reading 2 length bytes
    _LEN4 = 3           # v3: reading 4 length bytes
    _BODY = 4           # reading the frame body (and v3 checksum)

    _MAX_LEN = 1024

    def __init__(self):
        self._buf = bytearray()      # bytes not yet part of a complete frame
        self._state = self._MAGIC
        self._length = 0             # declared body length of current frame
        self._need = 0               # total bytes still needed in _BODY
        self._dead = False           # a fatal error stops all further parsing
        self._closed = False
        self._out = []               # records emitted by the current feed()
        self._errors = []
        self._records = 0            # successfully decoded frame count

    # ------------------------------------------------------------------
    def feed(self, chunk):
        """Consume one chunk (bytes/bytearray) and return new records.

        Never raises for malformed data: parse failures are collected and
        exposed through :meth:`errors`.
        """
        out = []
        self._out = out
        if not self._dead and not self._closed and chunk:
            # A single bounded buffer: it only ever holds the tail of one
            # in-flight frame, so its size stays O(MAX_LEN), never growing
            # with the total stream length.
            self._buf.extend(bytes(chunk))
            self._parse()
        self._out = None
        return out

    def close(self):
        """Mark the stream complete.

        Any bytes belonging to a truncated trailing frame are discarded,
        matching the reference whole-buffer semantics.
        """
        self._closed = True
        # Drop an incomplete trailing frame; no error is recorded for it.
        self._buf.clear()
        self._state = self._MAGIC
        self._length = 0
        self._need = 0
        return None

    def cost(self):
        """Number of successfully decoded records."""
        return self._records

    def errors(self):
        """Return a copy of the parse errors collected so far."""
        return list(self._errors)

    # ------------------------------------------------------------------
    def _parse(self):
        buf = self._buf
        pos = 0                       # start of the next unconsumed byte
        n = len(buf)
        state = self._state
        dead = self._dead

        while not dead:
            if state == self._MAGIC:
                if pos >= n:
                    break
                ver = buf[pos]
                pos += 1
                if ver == 1:
                    state = self._LEN1
                elif ver == 2:
                    state = self._LEN2
                elif ver == 3:
                    state = self._LEN4
                else:
                    # Fatal: the reference parser stops at a bad magic.
                    self._errors.append("badmagic")
                    dead = True
                    break

            elif state == self._LEN1:
                if pos >= n:
                    break
                ln = buf[pos]
                pos += 1
                if ln > self._MAX_LEN:
                    self._errors.append("toolong")
                    dead = True
                    break
                self._length = ln
                self._need = ln
                state = self._BODY

            elif state == self._LEN2:
                if pos + 2 > n:
                    break
                ln = (buf[pos] << 8) | buf[pos + 1]
                pos += 2
                if ln > self._MAX_LEN:
                    self._errors.append("toolong")
                    dead = True
                    break
                self._length = ln
                self._need = ln
                state = self._BODY

            elif state == self._LEN4:
                if pos + 4 > n:
                    break
                ln = ((buf[pos] << 24) | (buf[pos + 1] << 16)
                      | (buf[pos + 2] << 8) | buf[pos + 3])
                pos += 4
                if ln > self._MAX_LEN:
                    self._errors.append("toolong")
                    dead = True
                    break
                self._length = ln
                # v3 needs the body plus one checksum byte.
                self._need = ln + 1
                state = self._BODY

            else:  # state == self._BODY
                if pos + self._need > n:
                    break
                ln = self._length
                if self._need == ln:
                    # v1 / v2: body only
                    total = sum(buf[pos:pos + ln])
                    pos += ln
                    self._records += 1
                    self._out.append(float(total))
                else:
                    # v3: body followed by a checksum byte
                    body = buf[pos:pos + ln]
                    total = sum(body)
                    chk = buf[pos + ln]
                    pos += ln + 1
                    if (total & 0xFF) != chk:
                        # Non-fatal: record is rejected, parsing continues.
                        self._errors.append("badsum")
                    else:
                        self._records += 1
                        self._out.append(float(total))
                state = self._MAGIC

        # Keep only the unconsumed tail (a partial frame at most).
        if pos:
            del buf[:pos]
        self._state = state
        self._dead = dead
