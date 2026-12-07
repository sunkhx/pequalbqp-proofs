#!/usr/bin/env bash
# Regression test: reemit/roster.jsonl matches all landed Outside/ files on disk.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
python3 -I "$ROOT/.github/scripts/reemit_receipts.py" validate "$ROOT/reemit/roster.jsonl" >/dev/null
python3 -I "$ROOT/.github/scripts/reemit_receipts.py" validate "$ROOT/reemit/pilot-roster.jsonl" >/dev/null
python3 - "$ROOT" <<'PY'
import hashlib, json, pathlib, sys
root = pathlib.Path(sys.argv[1])
rows = [json.loads(l) for l in (root / "reemit/roster.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
for r in rows:
    p = root / r["path"]
    assert p.is_file(), f"missing {r['path']}"
    assert hashlib.sha256(p.read_bytes()).hexdigest() == r["sha256"], f"sha mismatch for {r['path']}"
print(f"OK: verified {len(rows)} roster entries against on-disk Lean files")
PY
