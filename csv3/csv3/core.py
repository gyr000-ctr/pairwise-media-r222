"""csv3: split-invariant streaming CSV column counter (standard library only).

The wire format is the one exercised by ``tests/test_core.py``:

* the first line is a version header; after surrounding whitespace is
  stripped it must be exactly ``#csv1``, ``#csv2`` or ``#csv3``;
* ``#csv1`` and ``#csv3`` use ``,`` as the field separator, ``#csv2`` uses
  a tab;
* only ``#csv3`` interprets ASCII double quotes, and it does so with a
  naive toggle (every ``"`` flips the flag; there are no escape rules);
* a separator outside quotes adds one to the column count; a newline
  outside quotes ends the row and emits the column count as a ``float``;
* a record longer than 512 characters is rejected with ``toolong``; rows
  finished before that point are still emitted;
* input is decoded as UTF-8 with ``errors="replace"`` and record lengths
  count decoded characters, not bytes.

All state (header buffer, quote flag, column count, record length,
incremental UTF-8 decoder state and the pending inter-document header
look-ahead) lives on the instance and is updated on every ``feed`` call,
so cutting the stream at *any* byte offset -- inside a quoted field,
between two doubled quotes, inside a multi-byte UTF-8 sequence or inside
the version header itself -- gives exactly the same result as feeding the
whole stream at once.  The parser never keeps emitted rows or record
bodies: memory use is constant (a few hundred bytes plus the current
decoded chunk).

Error codes
-----------
``badver``    the version header is not one of the three markers (the
              stream is rejected and no rows are emitted)
``toolong``   a record exceeds 512 characters
``badquote``  the input ended while a ``#csv3`` quoted field was still open

The first error is reported once; after a fatal error the parser ignores
further input and ``feed`` returns an empty list.  ``close`` is idempotent
and never raises.

Consecutive version headers
---------------------------
If a line at the start of a record is exactly one of the three markers,
it acts as a fresh version header: the active separator/quote rule is
switched and the per-record state (quote flag, column count, record
length) is reset.  This mirrors "the three header kinds appearing one
after another on the same instance"; ordinary data lines are unaffected.
"""

import codecs

_LF = "\n"
_QUOTE = '"'
_COMMA = ","
_TAB = "\t"

_MARKERS = ("#csv1", "#csv2", "#csv3")
_MODE_BY_MARKER = {"#csv1": 1, "#csv2": 2, "#csv3": 3}
_SEP_BY_MARKER = {"#csv1": _COMMA, "#csv2": _TAB, "#csv3": _COMMA}

_MAX_RECORD = 512


class Csv3:
    """Incremental column counter for the csv1/csv2/csv3 streams."""

    def __init__(self):
        #: Incremental UTF-8 decoder; ``errors="replace"`` makes its output
        #: identical to a one-shot ``data.decode("utf-8", "replace")`` even
        #: when cuts fall inside a multi-byte sequence.
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

        self._closed = False
        self._fatal = None          # None / "badver" / "toolong" / "badquote"

        # ---- first line (version header) ------------------------------
        self._mode = 0              # 0 until the header is accepted
        self._sep = _COMMA
        self._h_started = False     # a non-whitespace header char was seen
        self._h_after = False       # whitespace seen after header content
        self._h_buf = ""            # at most the 5 header characters

        # ---- body -----------------------------------------------------
        self._quote = False        # csv3 naive quote toggle
        self._cols = 1             # columns in the current record
        self._size = 0             # characters in the current record
        self._total = 0            # exact integer sum of completed row widths
        self._line_start = False   # next char may begin a version header
        self._cand = ""            # pending possible header ("" = none)

    # ------------------------------------------------------------------ API
    def feed(self, chunk):
        """Feed one chunk of bytes and return rows completed by it.

        ``chunk`` may be ``bytes``, ``bytearray``, ``memoryview`` or (for
        convenience) ``str``.  The return value is a list of ``float``
        column counts.  This method never raises for malformed input.
        """
        if self._fatal is not None or self._closed:
            return []

        if isinstance(chunk, str):
            data = chunk.encode("utf-8", "replace")
        elif isinstance(chunk, bytes):
            data = chunk
        else:
            data = bytes(chunk)

        out = []
        if not data:
            return out

        text = self._decoder.decode(data)
        if text:
            self._scan(text, out)
        return out

    def close(self):
        """Flush the decoder and finalize the stream.  Idempotent."""
        if self._closed:
            return
        self._closed = True
        if self._fatal is not None:
            return

        tail = self._decoder.decode(b"", final=True)
        if tail:
            self._scan(tail, [])
            if self._fatal is not None:
                return

        if self._mode == 0:
            # The whole input was one line (no newline): it is the header.
            if (self._h_started and self._h_buf in _MARKERS):
                marker = self._h_buf
                self._mode = _MODE_BY_MARKER[marker]
                self._sep = _SEP_BY_MARKER[marker]
            else:
                self._fatal = "badver"
            return

        if self._cand:
            # A possible header at end of input turned out to be an
            # unterminated data line; replay it exactly as data.
            pending = self._cand
            self._cand = ""
            self._scan(pending, [])
            if self._fatal is not None:
                return

        if self._mode == 3 and self._quote:
            self._fatal = "badquote"

    def cost(self):
        """Return the sum of the column counts of all completed rows."""
        return float(self._total)

    def errors(self):
        """Return the error-code list (empty when the stream is well formed)."""
        return [self._fatal] if self._fatal is not None else []

    # ------------------------------------------------------------ internals
    def _scan(self, text, out):
        """Run the character state machine over already-decoded text."""
        in_head = self._mode == 0
        h_started = self._h_started
        h_after = self._h_after
        h_buf = self._h_buf

        mode = self._mode
        sep = self._sep
        quote = self._quote
        cols = self._cols
        size = self._size
        total = self._total
        line_start = self._line_start
        cand = self._cand

        fatal = None
        markers = _MARKERS
        lf = _LF
        quote_ch = _QUOTE
        max_record = _MAX_RECORD

        for ch in text:
            # ----------------------------------------------- version header
            if in_head:
                if ch == lf:
                    if h_started and h_buf in markers:
                        mode = _MODE_BY_MARKER[h_buf]
                        sep = _SEP_BY_MARKER[h_buf]
                        in_head = False
                        line_start = True
                        h_started = False
                        h_after = False
                        h_buf = ""
                        continue
                    fatal = "badver"
                    break
                if ch.isspace():
                    if h_started:
                        h_after = True
                    continue
                if not h_started:
                    h_started = True
                elif h_after:
                    fatal = "badver"       # internal whitespace
                    break
                if len(h_buf) >= 5:
                    fatal = "badver"       # longer than any marker
                    break
                h_buf += ch
                if not any(m.startswith(h_buf) for m in markers):
                    fatal = "badver"       # diverged from every marker
                    break
                continue

            # --------------------------------- possible consecutive header
            if cand:
                cand += ch
                if len(cand) <= 5:
                    ok = False
                    for m in markers:
                        if m.startswith(cand):
                            ok = True
                            break
                    if ok:
                        continue           # still could become a header
                    # Not a header: this whole line is data.  Replay it.
                    for c2 in cand:
                        if c2 == lf and not quote:
                            out.append(float(cols))
                            total += cols
                            cols = 1
                            size = 0
                            line_start = True
                            continue
                        if mode == 3 and c2 == quote_ch:
                            quote = not quote
                        elif c2 == sep and not quote:
                            cols += 1
                        size += 1
                        if size > max_record:
                            fatal = "toolong"
                            break
                    cand = ""
                    if fatal is not None:
                        break
                    continue
                # Exactly six characters: a header only if a marker + LF.
                if cand[5] == lf and cand[:5] in markers:
                    marker = cand[:5]
                    mode = _MODE_BY_MARKER[marker]
                    sep = _SEP_BY_MARKER[marker]
                    quote = False
                    cols = 1
                    size = 0
                    line_start = True
                    cand = ""
                    continue
                for c2 in cand:
                    if c2 == lf and not quote:
                        out.append(float(cols))
                        total += cols
                        cols = 1
                        size = 0
                        line_start = True
                        continue
                    if mode == 3 and c2 == quote_ch:
                        quote = not quote
                    elif c2 == sep and not quote:
                        cols += 1
                    size += 1
                    if size > max_record:
                        fatal = "toolong"
                        break
                cand = ""
                if fatal is not None:
                    break
                continue

            # ------------------------------------------------------- body
            if line_start:
                line_start = False
                if ch == "#":
                    cand = "#"
                    continue
            if ch == lf and not quote:
                out.append(float(cols))
                total += cols
                cols = 1
                size = 0
                line_start = True
                continue
            if mode == 3 and ch == quote_ch:
                quote = not quote
            elif ch == sep and not quote:
                cols += 1
            size += 1
            if size > max_record:
                fatal = "toolong"
                break

        self._mode = mode
        self._sep = sep
        self._quote = quote
        self._cols = cols
        self._size = size
        self._total = total
        self._line_start = line_start
        self._cand = cand
        self._h_started = h_started
        self._h_after = h_after
        self._h_buf = h_buf
        if fatal is not None:
            self._fatal = fatal
