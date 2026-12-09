"""ssestream3

Streaming SSE-style event parser.

This is a chunk-independent reimplementation of the reference semantics
(see tests/test_core.py::_ref):

* bytes are decoded as UTF-8 with ``replace``; an incremental decoder
  gives exactly the same characters regardless of where chunks are cut,
  including in the middle of a multi-byte sequence;
* lines are separated by ``"\\n"``; the first line is the version tag;
* a body line longer than 256 *characters* produces a ``toolong`` error
  and stops all further processing (already dispatched events are kept;
  an event still pending at that point is flushed at end of stream);
* an empty line dispatches the pending event as
  ``float(sum(float(v) for v in buf))``;
* ``data:`` lines contribute their stripped payload to the pending
  event; every other line is ignored;
* a pending event left over at end of stream is dispatched on close.

All parser state is bounded independently of stream length: at most one
line (257 characters) plus a handful of scalars is ever retained, and
parsed events are returned from :meth:`feed` instead of being buffered.

Only the Python standard library is used.
"""

import codecs
from math import isfinite as math_isfinite

_VERSIONS = frozenset(("__sse1__", "__sse2__", "__sse3__"))
_MAX_LINE = 256
_CAP = _MAX_LINE + 1          # characters retained for a body line
# A valid stripped version tag is at most 9 characters; once the running
# stripped form exceeds this many characters it can never match.
_V_CAP = 32

# CPython 3.12+ sums floats with Neumaier compensation; older (and some
# alternative) interpreters use plain left-to-right addition. Detect the
# local flavor so the streamed result matches whatever sum() the
# reference implementation uses on this interpreter: naive summation
# rounds 1e16 + 1 back to 1e16 and ends at 0.0 here, Neumaier keeps 1.0.
_NEUMAIER = sum([1e16, 1.0, -1e16]) == 1.0

_STAGE_VERSION = 0
_STAGE_BODY = 1


class SseStream3:
    def __init__(self):
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._stage = _STAGE_VERSION
        # Residual (not yet newline-terminated) body line.
        self._pending = ""
        # Streaming, memory-bounded form of the version line's strip().
        self._v_core = ""       # non-trailing content after leading ws
        self._v_ws = 0          # trailing whitespace run length
        self._v_bad = False     # stripped form already too long to match
        # Pending event accumulator. The reference uses the built-in
        # sum() on a list of floats, which (CPython 3.12+) is Neumaier
        # compensated summation starting from the integer 0. It is
        # reproduced here with O(1) streaming state so an arbitrarily
        # long event stays within the memory cap:
        #   _sum  - running result (f_result)
        #   _comp - accumulated lost-bit compensation (c)
        #   _plain - switched to plain addition after an inf/nan step;
        #            CPython bails out of compensation in that case
        self._sum = 0.0
        self._comp = 0.0
        self._plain = False
        self._has_data = False
        # Fatal-error state: the reference stops at the first error.
        self._dead = False
        self._fatal = None       # error name once dead
        self._closed = False
        self._errors = []
        self._fed = 0           # total bytes accepted through feed()

    # ------------------------------------------------------------------ #
    # version line (bounded streaming strip)
    # ------------------------------------------------------------------ #
    def _note_version(self, text):
        """Feed version-line characters into the bounded strip state."""
        if self._v_bad:
            return
        core = self._v_core
        ws = self._v_ws
        for ch in text:
            if ch.isspace():
                if core:
                    ws += 1
            else:
                if ws:
                    core += " " * ws
                    ws = 0
                core += ch
                if len(core) > _V_CAP:
                    self._v_bad = True
                    self._v_core = ""
                    self._v_ws = 0
                    return
        self._v_core = core
        self._v_ws = ws

    def _finish_version(self, line):
        self._note_version(line)
        self._stage = _STAGE_BODY
        if self._v_bad or self._v_core not in _VERSIONS:
            # Reference: bad version yields no events and the rest of
            # the stream is never inspected.
            self._fail("badver")

    # ------------------------------------------------------------------ #
    # body lines
    # ------------------------------------------------------------------ #
    def _add(self, value):
        """Stream one value, mirroring CPython's compensated sum().

        CPython's _sum_floats keeps a plain running fresult and a
        compensation c that is folded in only at the end; if any input
        or intermediate result is non-finite it bails out and restarts
        with plain left-to-right addition. Since fresult already equals
        the naive prefix sum, switching to plain addition here and
        dropping c produces the identical result without buffering the
        event's values.
        """
        if not self._has_data:
            # sum() starts at the integer 0; the first float goes
            # through 0 + x (e.g. 0 + -0.0 yields positive zero).
            self._sum = 0.0 + value
            self._comp = 0.0
            self._plain = not math_isfinite(self._sum)
            self._has_data = True
            return
        if not _NEUMAIER or self._plain:
            # Plain left-to-right summation (interpreters whose sum()
            # has no compensation, or after CPython bails out on an
            # intermediate inf/nan).
            self._sum = self._sum + value
            return
        if not math_isfinite(value):
            self._plain = True
            self._comp = 0.0
            self._sum = self._sum + value
            return
        fresult = self._sum + value
        if not math_isfinite(fresult):
            self._plain = True
            self._comp = 0.0
            self._sum = fresult
            return
        if abs(self._sum) >= abs(value):
            adjust = (self._sum - fresult) + value
        else:
            adjust = (value - fresult) + self._sum
        self._comp = self._comp + adjust
        self._sum = fresult

    def _reset_event(self):
        self._sum = 0.0
        self._comp = 0.0
        self._plain = False
        self._has_data = False

    def _emit(self):
        if self._has_data:
            value = self._sum + self._comp
            self._reset_event()
            return [value]
        return []

    def _fail(self, name):
        # The reference stops reading after a fatal error but still
        # flushes a pending (undispatched) event at end of stream, so on
        # "toolong" the accumulator is deliberately left intact; a bad
        # version never produces events, and a malformed value poisons
        # its own event.
        self._dead = True
        self._fatal = name
        self._errors.append(name)
        if name != "toolong":
            self._reset_event()
        self._pending = ""

    def _handle_line(self, line):
        if self._stage == _STAGE_VERSION:
            self._finish_version(line)
            return []

        if len(line) > _MAX_LINE:
            self._fail("toolong")
            return []

        if line == "":
            # A blank line only dispatches while the stream is still
            # healthy: after a fatal error the reference has already
            # broken out of its loop and flushes the leftover event at
            # end of stream instead.
            if not self._dead:
                return self._emit()
            return []

        if line.startswith("data:"):
            payload = line[5:].strip()
            try:
                value = float(payload)
            except (ValueError, OverflowError):
                # Malformed numeric payload: reject it and stop, without
                # raising (the process must survive malformed events).
                self._fail("baddata")
                return []
            self._add(value)
        # Any other line (e.g. "id:7", comments) is ignored and does not
        # terminate the pending event.
        return []

    def _feed_text(self, text):
        emitted = []
        start = 0
        n = len(text)
        while start < n:
            nl = text.find("\n", start)
            if nl < 0:
                break
            if self._dead:
                # Keep draining input so chunking can never affect the
                # externally visible state.
                start = nl + 1
                continue
            line = text[start:nl]
            start = nl + 1
            if self._stage == _STAGE_BODY and self._pending:
                line = self._pending + line
                self._pending = ""
            emitted.extend(self._handle_line(line))

        tail = text[start:]
        if tail and not self._dead:
            if self._stage == _STAGE_VERSION:
                self._note_version(tail)
            else:
                room = _CAP - len(self._pending)
                if room > 0:
                    self._pending += tail[:room]
                if len(self._pending) > _MAX_LINE:
                    # Same outcome as the reference's end-of-line check,
                    # detected as early as possible to cap memory.
                    self._fail("toolong")
        return emitted

    # ------------------------------------------------------------------ #
    # public API
    # ------------------------------------------------------------------ #
    def feed(self, chunk):
        if self._closed or not chunk or self._dead:
            if chunk and not self._closed:
                self._fed += len(chunk)
            return []
        self._fed += len(chunk)
        text = self._decoder.decode(chunk)
        if not text:
            return []
        return self._feed_text(text)

    def close(self):
        if self._closed:
            return []
        self._closed = True
        emitted = []
        # An incomplete trailing multi-byte sequence becomes U+FFFD,
        # exactly like bytes.decode("utf-8", "replace") on the whole
        # stream.
        if not self._dead:
            tail = self._decoder.decode(b"", final=True)
            if tail:
                emitted = self._feed_text(tail)

        if self._dead:
            # The reference breaks out of its line loop on a fatal
            # error but then unconditionally flushes a leftover buf at
            # end of stream. Only "toolong" leaves the buf in place;
            # badver yields no events and baddata poisons its event.
            if self._fatal == "toolong" and self._has_data:
                emitted.extend(self._emit())
            return emitted

        if self._stage == _STAGE_VERSION:
            # The stream never carried a newline: the whole input is
            # the version line.
            self._stage = _STAGE_BODY
            if self._v_bad or self._v_core not in _VERSIONS:
                self._fail("badver")
            return emitted

        if self._pending:
            # Unterminated final line: split("\n") keeps it as a line.
            line = self._pending
            self._pending = ""
            emitted.extend(self._handle_line(line))
        if not self._dead and self._has_data:
            # Data lines with no terminating blank line: the reference
            # flushes the leftover buf.
            emitted.extend(self._emit())
        elif self._dead and self._fatal == "toolong" and self._has_data:
            emitted.extend(self._emit())
        return emitted

    def cost(self):
        """Total number of bytes accepted through :meth:`feed`."""
        return self._fed

    def errors(self):
        return list(self._errors)
