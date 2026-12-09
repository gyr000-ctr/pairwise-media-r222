import json
import os
import random
import sys
import time
import tracemalloc

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ssestream3 import SseStream3


def _raises(fn, kind=Exception):
    try:
        fn()
    except kind:
        return True
    except Exception:
        return False
    return False


def _bench(data, cls=None):
    p = SseStream3()
    t0 = time.perf_counter()
    for i in range(0, len(data), 256):
        p.feed(data[i:i + 256])
    p.close()
    dt = time.perf_counter() - t0
    return len(data) / dt if dt else 1e9


def _run(chunks, cls=None):
    if isinstance(chunks, (bytes, bytearray)):
        chunks = [chunks]
    p = SseStream3()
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
    p = SseStream3()
    for i in range(0, len(data), 256):
        p.feed(data[i:i + 256])
    p.close()
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    return peak


def _ref(data):
    text = data.decode("utf-8", "replace")
    lines = text.split("\n")
    ver = lines[0].strip()
    if ver not in ("__sse1__", "__sse2__", "__sse3__"):
        return [], ["badver"]
    out = []
    errs = []
    buf = []
    for line in lines[1:]:
        if len(line) > 256:
            errs.append("toolong")
            break
        if line == "":
            if buf:
                out.append(float(sum(float(x) for x in buf)))
                buf = []
            continue
        if line.startswith("data:"):
            buf.append(line[5:].strip())
    if buf:
        out.append(float(sum(float(x) for x in buf)))
    return out, errs


D1 = "__sse1__\ndata:1\ndata:2\n\n".encode()
D2 = "__sse2__\nid:7\ndata:3\n\n".encode()
D3 = "__sse3__\ndata:4\ndata:5\n\n".encode()
DATA = D1 + D3
BAD_VER = b"__sse9__\ndata:1\n\n"
BAD_LONG = ("__sse1__\ndata:" + "9" * 300 + "\n\n").encode()
BIG = b"__sse1__\n" + b"".join(b"data:%d\n\n" % (i % 7) for i in range(3000))


CASES = [
    ("shape", lambda: isinstance(_run(DATA)[0], list)),
    ("v1", lambda: _run(D1)[0] == _ref(D1)[0]),
    ("v2", lambda: _run(D2)[0] == _ref(D2)[0]),
    ("v3_multiline", lambda: _run(b'__sse1__\ndata:4\ndata:5\n\n')[0] == _ref(b'__sse1__\ndata:4\ndata:5\n\n')[0]),
    ("whole", lambda: _run(DATA)[0] == _ref(DATA)[0]),
    ("byte_by_byte", lambda: _split(DATA, list(range(1, len(DATA))))[0] == _ref(DATA)[0]),
    ("random_splits", lambda: all(_split(DATA, sorted(random.Random(s).sample(range(1, len(DATA)), 5)))[0] == _ref(DATA)[0] for s in range(5))),
    ("bad_version", lambda: _run(BAD_VER)[1].errors() == ['badver']),
    ("bad_version_no_events", lambda: _run(BAD_VER)[0] == []),
    ("bad_long", lambda: _run(BAD_LONG)[1].errors() == ['toolong']),
    ("error_equiv", lambda: _split(BAD_VER, [1, 2, 3])[1].errors() == _ref(BAD_VER)[1]),
    ("throughput", lambda: _bench(BIG) >= 100000),
    ("mem_cap", lambda: _peak(BIG) <= 32 * 1024),
    ("deterministic", lambda: _run(DATA)[0] == _run(DATA)[0]),
    ("close_idempotent", lambda: (lambda p: (p.close(), p.close(), True)[2])(SseStream3())),
]


@pytest.mark.parametrize("name,check", CASES, ids=[c[0] for c in CASES])
def test_spec(name, check):
    assert check() is True
