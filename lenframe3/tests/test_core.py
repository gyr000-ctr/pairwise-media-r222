import json
import os
import random
import sys
import time
import tracemalloc

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lenframe3 import LenFrame3


def _raises(fn, kind=Exception):
    try:
        fn()
    except kind:
        return True
    except Exception:
        return False
    return False


def _bench(data, cls=None):
    p = LenFrame3()
    t0 = time.perf_counter()
    for i in range(0, len(data), 256):
        p.feed(data[i:i + 256])
    p.close()
    dt = time.perf_counter() - t0
    return len(data) / dt if dt else 1e9


def _run(chunks, cls=None):
    if isinstance(chunks, (bytes, bytearray)):
        chunks = [chunks]
    p = LenFrame3()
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
    p = LenFrame3()
    for i in range(0, len(data), 256):
        p.feed(data[i:i + 256])
    p.close()
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    return peak


def _ref(data):
    out = []
    errs = []
    i = 0
    n = len(data)
    while i < n:
        ver = data[i]
        i += 1
        if ver == 1:
            if i + 1 > n:
                break
            ln = data[i]
            i += 1
            if ln > 1024:
                errs.append("toolong")
                break
            if i + ln > n:
                break
            out.append(float(sum(data[i:i + ln])))
            i += ln
        elif ver in (2, 3):
            w = 2 if ver == 2 else 4
            if i + w > n:
                break
            ln = int.from_bytes(data[i:i + w], "big")
            i += w
            if ln > 1024:
                errs.append("toolong")
                break
            if ver == 3:
                if i + ln + 1 > n:
                    break
                body = data[i:i + ln]
                chk = data[i + ln]
                i += ln + 1
                if (sum(body) & 0xFF) != chk:
                    errs.append("badsum")
                    continue
                out.append(float(sum(body)))
            else:
                if i + ln > n:
                    break
                out.append(float(sum(data[i:i + ln])))
                i += ln
        else:
            errs.append("badmagic")
            break
    return out, errs


V1 = bytes([1, 2, 1, 2]) + bytes([1, 1, 3])
V2 = bytes([2, 0, 2, 5, 6]) + bytes([2, 0, 1, 7])
B3 = bytes([9, 8])
V3 = bytes([3, 0, 0, 0, 2]) + B3 + bytes([(sum(B3) & 0xFF)])
DATA = V1 + V2 + V3
BAD_MAGIC = bytes([7, 0])
BAD_LONG = bytes([2, 9, 9, 9])
BAD_SUM = bytes([3, 0, 0, 0, 1, 5, 0])
BIG = b"".join(bytes([1, 4]) + bytes([i % 251] * 4) for i in range(4000))


CASES = [
    ("shape", lambda: isinstance(_run(DATA)[0], list)),
    ("whole", lambda: _run(DATA)[0] == _ref(DATA)[0]),
    ("v1_only", lambda: _run(V1)[0] == _ref(V1)[0]),
    ("v2_only", lambda: _run(V2)[0] == _ref(V2)[0]),
    ("v3_only", lambda: _run(V3)[0] == _ref(V3)[0]),
    ("byte_by_byte", lambda: _split(DATA, list(range(1, len(DATA))))[0] == _ref(DATA)[0]),
    ("random_splits", lambda: all(_split(DATA, sorted(random.Random(s).sample(range(1, len(DATA)), 6)))[0] == _ref(DATA)[0] for s in range(5))),
    ("bad_magic", lambda: _run(BAD_MAGIC)[1].errors() == _ref(BAD_MAGIC)[1]),
    ("bad_long", lambda: _run(BAD_LONG)[1].errors() == _ref(BAD_LONG)[1]),
    ("bad_sum", lambda: _run(BAD_SUM)[1].errors() == _ref(BAD_SUM)[1]),
    ("error_class", lambda: _run(BAD_LONG)[1].errors() == ['toolong']),
    ("throughput", lambda: _bench(BIG) >= 100000),
    ("mem_cap", lambda: _peak(BIG) <= 32 * 1024),
    ("deterministic", lambda: _run(DATA)[0] == _run(DATA)[0]),
    ("equiv_errors", lambda: _split(DATA, [1, 2, 3, 5])[1].errors() == _ref(DATA)[1]),
]


@pytest.mark.parametrize("name,check", CASES, ids=[c[0] for c in CASES])
def test_spec(name, check):
    assert check() is True
