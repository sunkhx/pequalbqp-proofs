#!/usr/bin/env bash
# Regression test: /desk/head and /desk/data/head.json export required schema keys cleanly.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PYTHONPATH="$ROOT" python3 - <<'PY'
import json
from desk import test_ledger
from desk.server import Application
fx = test_ledger.DeskTests(); fx.setUp()
try:
    app = Application(fx.ledger, "test", test_ledger.KEY, lambda: fx.now + 30)
    def get(path):
        st = []
        raw = b"".join(app({"REQUEST_METHOD": "GET", "PATH_INFO": path, "QUERY_STRING": ""}, lambda s, h: st.append(int(s[:3]))))
        assert st[0] == 200, (path, st[0])
        return json.loads(raw)
    h = get("/desk/head")
    assert h["schema"] == "pbqp-head/1"
    assert "checked_surplus" in h["counters"]
    sh = get("/desk/data/head.json")
    assert sh["schema"] == "pbqp-export/1"
    assert len(sh["files"]) >= 25
    print(f"OK: head & sharded export verified ({len(sh['files'])} modules)")
finally:
    fx.doCleanups()
PY
