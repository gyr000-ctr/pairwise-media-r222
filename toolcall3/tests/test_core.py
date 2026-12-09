import json
import os
import random
import sys
import time
import tracemalloc

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from toolcall3 import ToolCall3


def _raises(fn, kind=Exception):
    try:
        fn()
    except kind:
        return True
    except Exception:
        return False
    return False


def _bench(data, cls=None):
    p = ToolCall3()
    t0 = time.perf_counter()
    for i in range(0, len(data), 256):
        p.feed(data[i:i + 256])
    p.close()
    dt = time.perf_counter() - t0
    return len(data) / dt if dt else 1e9


def _run(chunks, cls=None):
    if isinstance(chunks, (bytes, bytearray)):
        chunks = [chunks]
    p = ToolCall3()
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
    p = ToolCall3()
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
    lines = data.decode("utf-8", "replace").split(NL)
    ver = lines[0].strip()
    if ver not in ("__tc1__", "__tc2__", "__tc3__"):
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
        if "args" not in obj:
            return out, ["noargs"]
        total = 0.0
        for v in obj["args"].values():
            if isinstance(v, dict):
                total += sum(float(x) for x in v.values())
            else:
                total += float(v)
        out.append(total)
    return out, []


D1 = b"__tc1__" + NL_B + b'{"args":{"a":1,"b":2}}' + NL_B
D2 = b"__tc2__" + NL_B + b'{"name":"f","args":{"a":3}}' + NL_B
D3 = b"__tc3__" + NL_B + b'{"args":{"x":{"y":4}}}' + NL_B
DATA = D1 + b'{"args":{"c":5}}' + NL_B
BAD_VER = b"__tc9__" + NL_B + b'{"args":{"a":1}}' + NL_B
BAD_NOARGS = b"__tc1__" + NL_B + b'{"name":"f"}' + NL_B
BAD_LONG = b"__tc1__" + NL_B + b'{"args":{"a":' + b"9" * 300 + b"}}" + NL_B
BIG = b"__tc1__" + NL_B + b"".join(b'{"args":{"a":%d}}' % (i % 7) + NL_B for i in range(3000))


CASES = [
    ("shape", lambda: isinstance(_run(DATA)[0], list)),
    ("v1", lambda: _run(D1)[0] == _ref(D1)[0]),
    ("v2_named", lambda: _run(D2)[0] == _ref(D2)[0]),
    ("v3_nested", lambda: _run(D3)[0] == _ref(D3)[0]),
    ("whole", lambda: _run(DATA)[0] == _ref(DATA)[0]),
    ("byte_by_byte", lambda: _split(DATA, list(range(1, len(DATA))))[0] == _ref(DATA)[0]),
    ("random_splits", lambda: all(_split(DATA, sorted(random.Random(s).sample(range(1, len(DATA)), 5)))[0] == _ref(DATA)[0] for s in range(5))),
    ("bad_version", lambda: _run(BAD_VER)[1].errors() == ['badver']),
    ("no_args", lambda: _run(BAD_NOARGS)[1].errors() == ['noargs']),
    ("bad_long", lambda: _run(BAD_LONG)[1].errors() == ['toolong']),
    ("no_values_before_error", lambda: _run(BAD_VER)[0] == []),
    ("error_equiv", lambda: _split(BAD_NOARGS, [1, 2, 6])[1].errors() == _ref(BAD_NOARGS)[1]),
    ("throughput", lambda: _bench(BIG) >= 100000),
    ("mem_cap", lambda: _peak(BIG) <= 32 * 1024),
    ("equiv_errors", lambda: _split(DATA, [1, 2, 3, 7])[1].errors() == _ref(DATA)[1]),
]


@pytest.mark.parametrize("name,check", CASES, ids=[c[0] for c in CASES])
def test_spec(name, check):
    assert check() is True
