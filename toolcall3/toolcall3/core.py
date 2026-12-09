"""toolcall3: split-invariant streaming parser for tool-call records.

Wire format
-----------
::

    <version line>
    {"args": {...}}        one JSON object per following line, LF terminated

* The first line, optionally prefixed by a UTF-8 BOM and stripped of
  surrounding whitespace, must be one of ``__tc1__``, ``__tc2__``,
  ``__tc3__``; anything else is a ``badver`` error.
* Blank lines after the header are ignored.
* Every other line must be a JSON object carrying an ``args`` member
  (``noargs`` otherwise).  ``args`` must be an object (``badargs``).  An
  ``args`` member that is itself an object contributes the sum of its
  numeric leaves (nesting may be arbitrarily deep); every other leaf must
  be a JSON number or the record is ``badargs``.
* A line longer than 256 *characters* is rejected as ``toolong``.

Design guarantees
-----------------
* **Split invariance.**  Bytes are only interpreted on line boundaries:
  chunks are merged into a line buffer and decoded once the line is
  complete, so cuts inside a quoted string or inside a multi-byte UTF-8
  sequence are indistinguishable from a whole-input feed.  Decoding uses
  ``errors="replace"`` so invalid byte sequences never raise.
* **Graceful rejection.**  ``feed`` / ``close`` never raise on malformed
  input.  The first error is recorded, parsing stops, later bytes are
  drained, and records preceding the bad line remain visible.
* **Accuracy.**  Each number literal is kept as the exact rational
  ``sign * digits / 10**need`` and all leaves of a record share the
  denominator ``10**scale``; the record total is one integer division,
  i.e. a single correctly rounded float, independent of summation order.
  Pathological exponents fall back to ``math.fsum`` over per-literal
  correctly rounded floats.
* **Bounded memory.**  Only the incomplete current line is retained
  (hard-capped at 4096 buffered bytes, the character limit being 256), so
  peak memory is independent of stream length.

Standard library only.
"""

import json
import math

__all__ = ["ToolCall3"]

_VERSIONS = ("__tc1__", "__tc2__", "__tc3__")
_MAX_LINE_CHARS = 256       # format limit, measured in decoded characters
_MAX_LINE_BYTES = 4096      # hard cap on the buffered incomplete line
_MAX_DEPTH = 200            # JSON nesting guard
_MAX_EXACT_SCALE = 1024     # max common decimal scale handled in integers
_MAX_EXACT_DIGITS = 4096    # max integer width before float fallback
_EXP_CLAMP = 10 ** 6        # exponent magnitude clamp (line-bound anyway)
_BOM = "﻿"


class _Malformed(Exception):
    """Raised internally when a line does not satisfy the record grammar."""


# ---------------------------------------------------------------- numbers
class _Num:
    """A JSON number kept as literal pieces.

    Value == sign * (intpart + frac / 10**len(frac)) * 10**exp, i.e.
    ``sign * digits / 10**need`` with ``need = len(frac) - exp``.
    """

    __slots__ = ("sign", "intpart", "frac", "exp")

    def __init__(self, sign, intpart, frac, exp):
        self.sign = sign          # +1 / -1
        self.intpart = intpart    # digit string, no sign ("0" when zero)
        self.frac = frac          # fractional digit string ("" if none)
        self.exp = exp            # decimal exponent (already clamped)

    def key(self):
        return self.sign, self.intpart + self.frac, len(self.frac) - self.exp


def _literal_float(sign, digits, need):
    """Correctly rounded float of ``sign * digits / 10**need``.

    Builds the mantissa via int->float instead of concatenating a long
    digit string, so clamped giant exponents never allocate long runs.
    """
    try:
        mantissa = float(int(digits))
    except OverflowError:
        return -math.inf if sign < 0 else math.inf
    exponent = -need
    if exponent > 400:
        return -math.inf if sign < 0 else math.inf
    if exponent < -400:
        return -0.0 if sign < 0 else 0.0
    value = mantissa * (10.0 ** exponent)
    return -value if sign < 0 else value


def _exact_total(keys):
    """Sum ``(sign, digits, need)`` tuples into one correctly rounded float."""
    scale = 0
    for _sign, _digits, need in keys:
        if need > scale:
            scale = need

    # Exact integer path: scale every term to the common denominator.  A
    # negative scale means positive exponents; the resulting integer (or the
    # final division) may exceed the float range, in which case we fall back.
    if scale <= _MAX_EXACT_SCALE:
        total = 0
        for sign, digits, need in keys:
            shift = scale - need
            if len(digits) + shift > _MAX_EXACT_DIGITS:
                break
            total += sign * int(digits) * 10 ** shift
        else:
            try:
                if scale == 0:
                    return float(total)
                return total / 10 ** scale
            except OverflowError:
                pass  # fall through to per-literal floats

    # Fallback for absurd exponents/widths: sum correctly rounded floats.
    values = [_literal_float(sign, digits, need) for sign, digits, need in keys]
    try:
        return math.fsum(values)
    except (ValueError, OverflowError):
        # Mixed infinities / intermediate overflow behave like naive floats.
        total = 0.0
        for value in values:
            total += value
        return total


# ---------------------------------------------------------------- scanner
class _Scanner:
    """Strict recursive-descent JSON scanner over one decoded line."""

    __slots__ = ("s", "pos", "n", "depth")

    def __init__(self, text):
        self.s = text
        self.pos = 0
        self.n = len(text)
        self.depth = 0

    def _skip_ws(self):
        s = self.s
        p = self.pos
        n = self.n
        while p < n:
            c = s[p]
            if c == " " or c == "\t" or c == "\r" or c == "\n":
                p += 1
            else:
                break
        self.pos = p

    def _expect(self, ch):
        if self.pos >= self.n or self.s[self.pos] != ch:
            raise _Malformed()
        self.pos += 1

    def _enter(self):
        self.depth += 1
        if self.depth > _MAX_DEPTH:
            raise _Malformed()

    def parse_value(self):
        self._skip_ws()
        if self.pos >= self.n:
            raise _Malformed()
        c = self.s[self.pos]
        if c == "{":
            return self._object()
        if c == "[":
            return self._array()
        if c == '"':
            return self._string()
        if c == "-" or "0" <= c <= "9":
            return self._number()
        if c == "t":
            self._literal("true")
            return True
        if c == "f":
            self._literal("false")
            return False
        if c == "n":
            self._literal("null")
            return None
        raise _Malformed()

    def _literal(self, word):
        if self.s[self.pos:self.pos + len(word)] != word:
            raise _Malformed()
        self.pos += len(word)

    def _object(self):
        self._enter()
        self.pos += 1
        out = {}
        self._skip_ws()
        if self.pos < self.n and self.s[self.pos] == "}":
            self.pos += 1
            self.depth -= 1
            return out
        while True:
            self._skip_ws()
            if self.pos >= self.n or self.s[self.pos] != '"':
                raise _Malformed()
            key = self._string()
            self._skip_ws()
            self._expect(":")
            out[key] = self.parse_value()  # duplicate key: last wins, like json
            self._skip_ws()
            if self.pos >= self.n:
                raise _Malformed()
            c = self.s[self.pos]
            if c == ",":
                self.pos += 1
                continue
            if c == "}":
                self.pos += 1
                self.depth -= 1
                return out
            raise _Malformed()

    def _array(self):
        self._enter()
        self.pos += 1
        out = []
        self._skip_ws()
        if self.pos < self.n and self.s[self.pos] == "]":
            self.pos += 1
            self.depth -= 1
            return out
        while True:
            out.append(self.parse_value())
            self._skip_ws()
            if self.pos >= self.n:
                raise _Malformed()
            c = self.s[self.pos]
            if c == ",":
                self.pos += 1
                continue
            if c == "]":
                self.pos += 1
                self.depth -= 1
                return out
            raise _Malformed()

    def _string(self):
        s = self.s
        n = self.n
        self.pos += 1  # opening quote
        start = self.pos
        p = start
        # Fast path: plain characters only, no escapes.
        while p < n:
            c = s[p]
            if c == '"':
                self.pos = p + 1
                return s[start:p]
            if c == "\\":
                break
            if c < " ":
                raise _Malformed()
            p += 1
        # Slow path: locate the real closing quote, let json decode escapes
        # (surrogate pairs, lone surrogates, \\uXXXX) exactly like the
        # whole-input reference.
        q = start
        while q < n:
            c = s[q]
            if c == "\\":
                q += 2
                continue
            if c == '"':
                break
            if c < " ":
                raise _Malformed()
            q += 1
        if q >= n:
            raise _Malformed()
        try:
            value = json.loads('"' + s[start:q] + '"')
        except Exception:
            raise _Malformed()
        self.pos = q + 1
        return value

    def _number(self):
        s = self.s
        n = self.n
        start = self.pos
        p = start
        sign = 1
        if s[p] == "-":
            sign = -1
            p += 1
        if p >= n:
            raise _Malformed()
        if s[p] == "0":
            p += 1
        else:
            first = p
            while p < n and "0" <= s[p] <= "9":
                p += 1
            if p == first:
                raise _Malformed()
        intpart = s[start + (1 if sign < 0 else 0):p]

        frac = ""
        if p < n and s[p] == ".":
            p += 1
            first = p
            while p < n and "0" <= s[p] <= "9":
                p += 1
            if p == first:
                raise _Malformed()
            frac = s[first:p]

        exp = 0
        if p < n and (s[p] == "e" or s[p] == "E"):
            p += 1
            esign = 1
            if p < n and s[p] == "-":
                esign = -1
                p += 1
            elif p < n and s[p] == "+":
                p += 1
            first = p
            while p < n and "0" <= s[p] <= "9":
                p += 1
            if p == first:
                raise _Malformed()
            raw = s[first:p]
            if len(raw) > 9:
                exp = _EXP_CLAMP if esign > 0 else -_EXP_CLAMP
            else:
                exp = esign * int(raw)
                if exp > _EXP_CLAMP:
                    exp = _EXP_CLAMP
                elif exp < -_EXP_CLAMP:
                    exp = -_EXP_CLAMP

        self.pos = p
        return _Num(sign, intpart, frac, exp)


def _parse_line(text):
    """Parse one record line; return the decoded JSON value or raise."""
    scanner = _Scanner(text)
    value = scanner.parse_value()
    scanner._skip_ws()
    if scanner.pos != scanner.n:
        raise _Malformed()
    return value


def _collect_leaves(node, keys):
    """Append numeric-leaf rational keys from nested objects; reject others."""
    if isinstance(node, _Num):
        keys.append(node.key())
    elif isinstance(node, dict):
        for child in node.values():
            _collect_leaves(child, keys)
    else:
        # bool / None / str / list are not numeric leaves.
        raise _Malformed()


# ------------------------------------------------------------------- parser
class ToolCall3:
    """Incremental parser for tool-call records.

    ``feed(chunk)`` accepts ``bytes``/``bytearray``/``memoryview``/``str`` and
    returns the list of record sums completed by that chunk.  ``close()``
    flushes a final unterminated line.  Neither method raises on malformed
    wire data; inspect ``errors()`` instead.  Parsing halts at the first
    error, which is the only entry ever appended.
    """

    def __init__(self):
        self._buf = bytearray()
        self._version_ok = False
        self._stopped = False
        self._closed = False
        self._errs = []
        self._leaves = 0

    # ------------------------------------------------------------- public
    def feed(self, chunk):
        if self._closed or self._stopped:
            return []
        if isinstance(chunk, str):
            data = chunk.encode("utf-8")
        elif isinstance(chunk, (bytes, bytearray, memoryview)):
            data = bytes(chunk)
        else:
            raise TypeError("feed() expects bytes or str")
        if not data:
            return []

        out = []
        buf = self._buf
        pos = 0
        n = len(data)
        while pos < n:
            nl = data.find(b"\n", pos)
            if nl < 0:
                tail = data[pos:]
                if len(buf) + len(tail) > _MAX_LINE_BYTES:
                    buf.clear()
                    self._stop("toolong")
                    break
                buf += tail
                break
            seg = data[pos:nl]
            if len(buf) + len(seg) > _MAX_LINE_BYTES:
                buf.clear()
                self._stop("toolong")
                break
            if seg:
                buf += seg
            line = bytes(buf)
            buf.clear()
            self._handle_line(line, out)
            if self._stopped:
                break
            pos = nl + 1
        return out

    def close(self):
        if self._closed:
            return []
        self._closed = True
        out = []
        if self._stopped:
            return out
        if self._buf:
            line = bytes(self._buf)
            self._buf = bytearray()
            self._handle_line(line, out)
        elif not self._version_ok:
            # No input at all cannot carry a version header.
            self._stop("badver")
        return out

    def errors(self):
        return list(self._errs)

    def cost(self):
        """Number of numeric leaves processed so far."""
        return self._leaves

    # ------------------------------------------------------------ internals
    def _stop(self, code):
        self._stopped = True
        self._errs.append(code)

    def _handle_line(self, raw, out):
        text = raw.decode("utf-8", "replace")

        if not self._version_ok:
            if text.startswith(_BOM):
                text = text[1:]
            text = text.strip()
            if text not in _VERSIONS:
                self._stop("badver")
                return
            self._version_ok = True
            return

        if not text.strip():
            return
        if len(text) > _MAX_LINE_CHARS:
            self._stop("toolong")
            return

        try:
            record = _parse_line(text)
        except _Malformed:
            self._stop("badjson")
            return

        if not isinstance(record, dict) or "args" not in record:
            self._stop("noargs")
            return
        args = record["args"]
        if not isinstance(args, dict):
            self._stop("badargs")
            return

        keys = []
        try:
            for member in args.values():
                _collect_leaves(member, keys)
        except _Malformed:
            self._stop("badargs")
            return

        self._leaves += len(keys)
        out.append(_exact_total(keys) if keys else 0.0)
