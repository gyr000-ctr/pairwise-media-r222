import json
import os
import random
import sys
import time
import tracemalloc

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ndjson3 import Ndjson3


def _raises(fn, kind=Exception):
    try:
        fn()
    except kind:
        return True
    except Exception:
        return False
    return False


def _bench(data, cls=None):
    p = Ndjson3()
    t0 = time.perf_counter()
    for i in range(0, len(data), 256):
        p.feed(data[i:i + 256])
    p.close()
    dt = time.perf_counter() - t0
    return len(data) / dt if dt else 1e9


def _run(chunks, cls=None):
    if isinstance(chunks, (bytes, bytearray)):
        chunks = [chunks]
    p = Ndjson3()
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
    p = Ndjson3()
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
    if ver not in ("__nd1__", "__nd2__", "__nd3__"):
        return [], ["badver"]
    out = []
    for line in lines[1:]:
        if not line.strip():
            continue
        if len(line) > 256:
            return out, ["toolong"]
        try:
            obj = json.loads(line)
        except Exception:
            return out, ["badjson"]
        if ver == "__nd1__":
            out.append(float(obj["v"]))
        elif ver == "__nd2__":
            out.append(float(obj["t"]) + float(obj["v"]))
        else:
            out.extend(float(x) for x in obj)
    return out, []


D1 = b'__nd1__\n{"v":1}\n{"v":2}\n'
D2 = b'__nd2__\n{"t":1,"v":2}\n'
D3 = b'__nd3__\n[1,2,3]\n'
DATA = D1 + b'{"v":3}\n'
BAD_VER = b'__nd9__\n{"v":1}\n'
BAD_JSON = b'__nd1__\nnot-json\n'
BAD_LONG = b'__nd1__\n' + b'{"v":' + b"9" * 300 + b'}\n'
BIG = b'__nd1__\n' + b"".join(b'{"v":%d}\n' % (i % 7) for i in range(3000))


CASES = [
    ("shape", lambda: isinstance(_run(DATA)[0], list)),
    ("v1", lambda: _run(D1)[0] == _ref(D1)[0]),
    ("v2", lambda: _run(D2)[0] == _ref(D2)[0]),
    ("v3_array", lambda: _run(D3)[0] == _ref(D3)[0]),
    ("whole", lambda: _run(DATA)[0] == _ref(DATA)[0]),
    ("byte_by_byte", lambda: _split(DATA, list(range(1, len(DATA))))[0] == _ref(DATA)[0]),
    ("random_splits", lambda: all(_split(DATA, sorted(random.Random(s).sample(range(1, len(DATA)), 5)))[0] == _ref(DATA)[0] for s in range(5))),
    ("bad_version", lambda: _run(BAD_VER)[1].errors() == ['badver']),
    ("bad_json", lambda: _run(BAD_JSON)[1].errors() == ['badjson']),
    ("bad_long", lambda: _run(BAD_LONG)[1].errors() == ['toolong']),
    ("no_events_before_error", lambda: _run(BAD_VER)[0] == []),
    ("error_equiv", lambda: _split(BAD_JSON, [1, 2, 5])[1].errors() == _ref(BAD_JSON)[1]),
    ("throughput", lambda: _bench(BIG) >= 100000),
    ("mem_cap", lambda: _peak(BIG) <= 32 * 1024),
    ("equiv_errors", lambda: _split(DATA, [1, 2, 3, 6])[1].errors() == _ref(DATA)[1]),
]


@pytest.mark.parametrize("name,check", CASES, ids=[c[0] for c in CASES])
def test_spec(name, check):
    assert check() is True
