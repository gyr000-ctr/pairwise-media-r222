import json
import os
import random
import sys
import time
import tracemalloc

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from csv3 import Csv3


def _raises(fn, kind=Exception):
    try:
        fn()
    except kind:
        return True
    except Exception:
        return False
    return False


def _bench(data, cls=None):
    p = Csv3()
    t0 = time.perf_counter()
    for i in range(0, len(data), 256):
        p.feed(data[i:i + 256])
    p.close()
    dt = time.perf_counter() - t0
    return len(data) / dt if dt else 1e9


def _run(chunks, cls=None):
    if isinstance(chunks, (bytes, bytearray)):
        chunks = [chunks]
    p = Csv3()
    out = []
    for c in chunks:
        out.extend(p.feed(c))
    p.close()
    return out, p


def _split(data, cuts, cls=None):
    parts = []
    prev = 0
    for c in cuts:
        parts.append(data[prev:c])
        prev = c
    parts.append(data[prev:])
    return _run(parts)


def _peak(data, cls=None):
    tracemalloc.start()
    p = Csv3()
    for i in range(0, len(data), 256):
        p.feed(data[i:i + 256])
    p.close()
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    return peak


NL = chr(10)
TAB = chr(9)
NL_B = bytes([10])

def _ref(data):
    text = data.decode("utf-8", "replace")
    lines = text.split(NL)
    mode = lines[0].strip()
    if mode not in ("#csv1", "#csv2", "#csv3"):
        return [], ["badver"]
    sep = "," if mode == "#csv1" else (TAB if mode == "#csv2" else ",")
    rows = []
    cols = 1
    quote = False
    size = 0
    body = NL.join(lines[1:])
    for ch in body:
        if ch == '"' and mode == "#csv3":
            quote = not quote
        elif ch == sep and not quote:
            cols += 1
        elif ch == NL and not quote:
            rows.append(cols)
            cols = 1
            size = 0
            continue
        size += 1
        if size > 512:
            return [float(x) for x in rows], ["toolong"]
    return [float(x) for x in rows], []


D1 = b"#csv1" + NL_B + b"a,b" + NL_B + b"1,2,3" + NL_B
D2 = b"#csv2" + NL_B + b"a" + TAB.encode() + b"b" + NL_B
D3 = b"#csv3" + NL_B + b"x,y,z" + NL_B
DATA = D1 + b"q,w,e" + NL_B
BAD_VER = b"#csv9" + NL_B + b"a,b" + NL_B
BAD_LONG = b"#csv1" + NL_B + b"a" * 600 + NL_B
BIG = b"#csv1" + NL_B + b"".join(b"1,2,3" + NL_B for _ in range(3000))


CASES = [
    ("shape", lambda: isinstance(_run(DATA)[0], list)),
    ("v1", lambda: _run(D1)[0] == _ref(D1)[0]),
    ("v2_tab", lambda: _run(D2)[0] == _ref(D2)[0]),
    ("v3_plain", lambda: _run(D3)[0] == _ref(D3)[0]),
    ("whole", lambda: _run(DATA)[0] == _ref(DATA)[0]),
    ("byte_by_byte", lambda: _split(DATA, list(range(1, len(DATA))))[0] == _ref(DATA)[0]),
    ("random_splits", lambda: all(_split(DATA, sorted(random.Random(s).sample(range(1, len(DATA)), 5)))[0] == _ref(DATA)[0] for s in range(5))),
    ("bad_version", lambda: _run(BAD_VER)[1].errors() == ['badver']),
    ("bad_version_no_rows", lambda: _run(BAD_VER)[0] == []),
    ("bad_long", lambda: _run(BAD_LONG)[1].errors() == ['toolong']),
    ("error_equiv", lambda: _split(BAD_VER, [1, 2, 4])[1].errors() == _ref(BAD_VER)[1]),
    ("throughput", lambda: _bench(BIG) >= 100000),
    ("mem_cap", lambda: _peak(BIG) <= 32 * 1024),
    ("deterministic", lambda: _run(DATA)[0] == _run(DATA)[0]),
    ("equiv_errors", lambda: _split(DATA, [1, 2, 3])[1].errors() == _ref(DATA)[1]),
]


@pytest.mark.parametrize("name,check", CASES, ids=[c[0] for c in CASES])
def test_spec(name, check):
    assert check() is True
